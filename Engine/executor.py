"""Trial execution and reproducibility bundle assembly for the worker."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from Engine.hardware import HardwareInfo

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


def _build_trial_env(
    data_path: str,
    output_dir: str,
    trial_params: Mapping[str, Any],
    trial_number: int,
) -> dict[str, str]:
    """Build an allow-listed environment for the trial subprocess."""
    env: dict[str, str] = {}
    for key in ("PATH", "SYSTEMROOT", "TEMP", "TMP"):
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    env["DATA_PATH"] = data_path
    env["OUTPUT_DIR"] = output_dir
    env["JANUS_TRIAL_PARAMS"] = json.dumps(dict(trial_params or {}))
    env["JANUS_TRIAL_NUMBER"] = str(trial_number)
    return env


@dataclass(frozen=True)
class TrialExecutionResult:
    """Outcome of running a single trial locally."""

    ok: bool
    metric: float | None
    error: str | None
    artifacts: list[Path]
    bundle: dict[str, Any] | None
    gpu_seconds: float
    aborted: bool = False


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _collect_artifacts(output_dir: Path) -> list[Path]:
    if not output_dir.is_dir():
        return []
    artifacts: list[Path] = []
    for entry in sorted(output_dir.iterdir()):
        if entry.is_file() and entry.suffix.lower() in ALLOWED_ARTIFACT_EXTS:
            artifacts.append(entry)
    return artifacts


def build_repro_bundle(
    *,
    assignment: Mapping[str, Any],
    hardware: HardwareInfo,
    code_sha256: str,
    dataset_sha256: str,
    started_at: datetime,
    finished_at: datetime,
) -> dict[str, Any]:
    """Assemble a Contract.md section 10 reproducibility bundle."""
    gpus = hardware.get("gpus") or []
    gpu_name = gpus[0]["name"] if gpus else None
    return {
        "code_sha256": code_sha256,
        "image_digest": str(assignment.get("image") or "host-python"),
        "dataset_sha256": dataset_sha256,
        "seed": int(assignment.get("seed", 0)),
        "params": dict(assignment.get("params") or {}),
        "python_version": platform.python_version(),
        "libraries": {},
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
    allow_host_exec: bool | None = None,
) -> TrialExecutionResult:
    """Run train.py inside workspace and collect metric, artifacts, and bundle.

    Host subprocess execution is disabled by default until the Docker sandbox
    (B8/B9) lands; pass allow_host_exec=True or set JANUS_ALLOW_HOST_EXEC=1
    only for trusted local tests. Never executes code fields from assignment.
    """
    host_exec_allowed = (
        os.getenv("JANUS_ALLOW_HOST_EXEC") == "1" if allow_host_exec is None else allow_host_exec
    )
    if not host_exec_allowed:
        return TrialExecutionResult(
            ok=False,
            metric=None,
            error=(
                "Host execution is disabled until the Docker sandbox (B8/B9) lands; "
                "set JANUS_ALLOW_HOST_EXEC=1 only for trusted local tests"
            ),
            artifacts=[],
            bundle=None,
            gpu_seconds=0.0,
        )

    workspace.mkdir(parents=True, exist_ok=True)
    data_dir = workspace / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    output_dir = workspace / "outputs"
    output_dir.mkdir(parents=True, exist_ok=True)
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
    limits = assignment.get("limits") or {}
    timeout_s = float(limits.get("timeout_s") or 3600)

    env = _build_trial_env(str(data_dir.resolve()), str(output_dir.resolve()), params, attempt)
    env["JANUS_SEED"] = str(int(assignment.get("seed", 0)))
    python_exec = os.getenv("JANUS_PYTHON_EXECUTABLE") or sys.executable

    started_at = datetime.now(UTC)
    t0 = time.monotonic()
    # Replaced by Docker sandbox runner in B8/B9.
    process = subprocess.Popen(  # noqa: S603
        [python_exec, "train.py"],
        cwd=str(workspace.resolve()),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    stdout_chunks: list[str] = []
    aborted = False
    timed_out = False

    while process.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            aborted = True
            process.terminate()
            break
        if time.monotonic() - t0 > timeout_s:
            timed_out = True
            process.terminate()
            break
        time.sleep(0.05)

    try:
        remaining_out, _ = process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        remaining_out, _ = process.communicate()
    if remaining_out:
        stdout_chunks.append(remaining_out)

    finished_at = datetime.now(UTC)
    duration_s = max(0.0, time.monotonic() - t0)
    # Wall-clock proxy on GPU hosts until B9 tracks per-trial GPU allocation.
    gpu_seconds = round(duration_s, 3) if hardware.get("gpus") else 0.0

    if aborted:
        return TrialExecutionResult(
            ok=False,
            metric=None,
            error="Trial aborted due to fencing",
            artifacts=[],
            bundle=None,
            gpu_seconds=gpu_seconds,
            aborted=True,
        )

    full_output = "".join(stdout_chunks)
    log_path = output_dir / "train.log"
    log_path.write_text(full_output, encoding="utf-8")

    if timed_out:
        return TrialExecutionResult(
            ok=False,
            metric=None,
            error=f"Trial timed out after {timeout_s}s",
            artifacts=_collect_artifacts(output_dir),
            bundle=None,
            gpu_seconds=gpu_seconds,
        )

    if process.returncode != 0:
        return TrialExecutionResult(
            ok=False,
            metric=None,
            error=f"Training exited with code {process.returncode}",
            artifacts=_collect_artifacts(output_dir),
            bundle=None,
            gpu_seconds=gpu_seconds,
        )

    last_metric: float | None = None
    for line in full_output.splitlines():
        match = METRIC_PATTERN.search(line)
        if match:
            with contextlib.suppress(ValueError):
                last_metric = float(match.group(1))

    if last_metric is None:
        return TrialExecutionResult(
            ok=False,
            metric=None,
            error="No METRIC=<float> found in stdout",
            artifacts=_collect_artifacts(output_dir),
            bundle=None,
            gpu_seconds=gpu_seconds,
        )

    bundle = build_repro_bundle(
        assignment=assignment,
        hardware=hardware,
        code_sha256=code_sha256,
        dataset_sha256=dataset_sha256,
        started_at=started_at,
        finished_at=finished_at,
    )
    return TrialExecutionResult(
        ok=True,
        metric=last_metric,
        error=None,
        artifacts=_collect_artifacts(output_dir),
        bundle=bundle,
        gpu_seconds=gpu_seconds,
    )


def trial_params_from_env() -> dict[str, Any]:
    """Helper for training scripts/tests reading JANUS_TRIAL_PARAMS."""
    raw = os.getenv("JANUS_TRIAL_PARAMS") or "{}"
    data: dict[str, Any] = json.loads(raw)
    return data
