"""Trial execution through the Docker sandbox and reproducibility bundle assembly."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from Engine.hardware import HardwareInfo
from sandbox import RunSpec, inspect_image_digest, inspect_runtime_metadata
from sandbox import run_in_sandbox as run_in_sandbox

METRIC_PATTERN = re.compile(r"METRIC\s*=\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)")
ALLOWED_ARTIFACT_EXTS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".svg",
    ".gif",
    ".webp",
    ".log",
    ".txt",
}
_DEFAULT_PIDS_LIMIT = 64


def _build_trial_env(
    data_path: str,
    output_dir: str,
    trial_params: Mapping[str, Any],
    trial_number: int,
) -> dict[str, str]:
    """Build an allow-listed environment for the sandboxed trial container."""
    return {
        "DATA_PATH": data_path,
        "OUTPUT_DIR": output_dir,
        "JANUS_TRIAL_PARAMS": json.dumps(dict(trial_params or {})),
        "JANUS_TRIAL_NUMBER": str(trial_number),
    }


@dataclass(frozen=True)
class TrialExecutionResult:
    """Outcome of running a single trial inside the sandbox."""

    ok: bool
    metric: float | None
    error: str | None
    artifacts: list[Path]
    bundle: dict[str, Any] | None
    gpu_seconds: float
    aborted: bool = False
    stdout_path: Path | None = None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_repro_bundle(
    *,
    assignment: Mapping[str, Any],
    hardware: HardwareInfo,
    code_sha256: str,
    dataset_sha256: str,
    started_at: datetime,
    finished_at: datetime,
    image_digest: str | None = None,
    python_version: str | None = None,
    libraries: Mapping[str, str] | None = None,
    gpu_index: int | None = None,
) -> dict[str, Any]:
    """Assemble a Contract.md section 10 reproducibility bundle."""
    gpus = hardware.get("gpus") or []
    gpu_name: str | None = None
    if gpus:
        if gpu_index is not None:
            matched = next((g for g in gpus if int(g["index"]) == gpu_index), None)
            gpu_name = matched["name"] if matched is not None else gpus[0]["name"]
        else:
            gpu_name = gpus[0]["name"]
    return {
        "code_sha256": code_sha256,
        "image_digest": image_digest if image_digest is not None else "unknown",
        "dataset_sha256": dataset_sha256,
        "seed": int(assignment.get("seed", 0)),
        "params": dict(assignment.get("params") or {}),
        "python_version": python_version if python_version is not None else "unknown",
        "libraries": dict(libraries) if libraries is not None else {},
        "hardware": {
            "cpu_cores": int(hardware["cpu_cores"]),
            "ram_gb": float(hardware["ram_gb"]),
            "gpu": gpu_name,
        },
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
    }


def execute_trial(
    assignment: Mapping[str, Any],
    workspace: Path,
    hardware: HardwareInfo,
    *,
    cancel_event: threading.Event | None = None,
    dataset_sha256: str = "",
    gpu_index: int | None = None,
) -> TrialExecutionResult:
    """Run train.py inside the Docker sandbox and collect metric, artifacts, and bundle.

    Never runs submitted code on the host and never executes code fields from
    assignment.
    """
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "data").mkdir(parents=True, exist_ok=True)
    (workspace / "outputs").mkdir(parents=True, exist_ok=True)
    script_path = workspace / "train.py"

    if not script_path.is_file():
        return TrialExecutionResult(
            ok=False,
            metric=None,
            error=f"Trial code not present at {script_path}",
            artifacts=[],
            bundle=None,
            gpu_seconds=0.0,
        )

    code_sha256 = _sha256_file(script_path)
    params = dict(assignment.get("params") or {})
    attempt = int(assignment.get("attempt", 1))
    limits_raw = assignment.get("limits") or {}
    requirements = assignment.get("requirements") or {}
    gpus = hardware.get("gpus") or []
    requires_gpu = bool(requirements.get("requires_gpu", False))
    selected_gpu_index: int | None = None
    if gpus and requires_gpu:
        raw_gpu_idx = gpu_index if gpu_index is not None else assignment.get("gpu_index")
        selected_gpu_index = int(raw_gpu_idx) if raw_gpu_idx is not None else int(gpus[0]["index"])

    env = _build_trial_env("/workspace/data", "/workspace/outputs", params, attempt)
    env["JANUS_SEED"] = str(int(assignment.get("seed", 0)))

    spec: RunSpec = {
        "image": str(assignment.get("image") or "python:3.12-slim"),
        "workdir": str(workspace.resolve()),
        "command": ["python", "train.py"],
        "env": env,
        "limits": {
            "cpus": float(limits_raw.get("cpus") or 1.0),
            "memory_gb": float(limits_raw.get("memory_gb") or 1.0),
            "pids": int(limits_raw.get("pids") or _DEFAULT_PIDS_LIMIT),
            "timeout_s": int(limits_raw.get("timeout_s") or 3600),
        },
        "gpu_index": selected_gpu_index,
    }

    image_digest = inspect_image_digest(spec["image"])
    python_version, libraries = inspect_runtime_metadata(
        spec["image"],
        image_digest=image_digest,
    )

    started_at = datetime.now(UTC)
    run_res = run_in_sandbox(spec, cancel_event=cancel_event)
    finished_at = datetime.now(UTC)

    stdout_path = Path(run_res["stdout_path"]) if run_res["stdout_path"] else None
    duration_s = float(run_res["duration_s"])
    gpu_seconds = round(duration_s, 3) if selected_gpu_index is not None else 0.0

    if cancel_event is not None and cancel_event.is_set():
        return TrialExecutionResult(
            ok=False,
            metric=None,
            error="Trial aborted due to fencing",
            artifacts=[],
            bundle=None,
            gpu_seconds=gpu_seconds,
            aborted=True,
            stdout_path=stdout_path,
        )

    artifacts = [Path(p) for p in run_res["artifacts"]]
    if stdout_path is not None and stdout_path.is_file():
        artifacts.append(stdout_path)

    if run_res["timed_out"]:
        return TrialExecutionResult(
            ok=False,
            metric=None,
            error=f"Trial timed out after {spec['limits']['timeout_s']}s",
            artifacts=artifacts,
            bundle=None,
            gpu_seconds=gpu_seconds,
            stdout_path=stdout_path,
        )

    if run_res["exit_code"] != 0:
        return TrialExecutionResult(
            ok=False,
            metric=None,
            error=f"Training exited with code {run_res['exit_code']}",
            artifacts=artifacts,
            bundle=None,
            gpu_seconds=gpu_seconds,
            stdout_path=stdout_path,
        )

    metric = run_res["metric"]
    if metric is None:
        return TrialExecutionResult(
            ok=False,
            metric=None,
            error="No METRIC=<float> found in stdout",
            artifacts=artifacts,
            bundle=None,
            gpu_seconds=gpu_seconds,
            stdout_path=stdout_path,
        )

    bundle = build_repro_bundle(
        assignment=assignment,
        hardware=hardware,
        code_sha256=code_sha256,
        dataset_sha256=dataset_sha256,
        started_at=started_at,
        finished_at=finished_at,
        image_digest=image_digest,
        python_version=python_version,
        libraries=libraries,
        gpu_index=selected_gpu_index,
    )
    return TrialExecutionResult(
        ok=True,
        metric=metric,
        error=None,
        artifacts=artifacts,
        bundle=bundle,
        gpu_seconds=gpu_seconds,
        stdout_path=stdout_path,
    )


def trial_params_from_env() -> dict[str, Any]:
    """Helper for training scripts/tests reading JANUS_TRIAL_PARAMS."""
    raw = os.getenv("JANUS_TRIAL_PARAMS") or "{}"
    data: dict[str, Any] = json.loads(raw)
    return data
