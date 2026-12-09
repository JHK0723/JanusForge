"""Legacy-compatible trial helper constants and env builder."""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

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
    workspace_path: str,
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
    env["DATA_PATH"] = workspace_path
    env["OUTPUT_DIR"] = output_dir
    env["JANUS_TRIAL_PARAMS"] = json.dumps(dict(trial_params or {}))
    env["JANUS_TRIAL_NUMBER"] = str(trial_number)
    return env


def _run_training_subprocess(
    workspace: str,
    log_path: str,
    trial_params: Mapping[str, Any],
    trial_number: int,
) -> tuple[int, float | None]:
    workspace_path = os.path.abspath(workspace)
    output_dir = os.path.join(workspace_path, "outputs")
    os.makedirs(output_dir, exist_ok=True)

    env = _build_trial_env(workspace_path, output_dir, trial_params, trial_number)
    python_executable = os.getenv("JANUS_PYTHON_EXECUTABLE") or sys.executable
    process = subprocess.Popen(  # noqa: S603
        [python_executable, "train.py"],
        cwd=workspace_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    last_metric: float | None = None
    with Path(log_path).open("w", encoding="utf-8") as log_file:
        stdout_stream: Iterable[str] = process.stdout or ()
        for line in stdout_stream:
            print(line.rstrip())
            log_file.write(line)
            match = METRIC_PATTERN.search(line)
            if match:
                with contextlib.suppress(ValueError):
                    last_metric = float(match.group(1))

    process.wait()
    return process.returncode, last_metric


def run_single_trial(
    job: Mapping[str, Any], workspace: str
) -> tuple[bool, float | None, str | None, list[str], dict[str, Any]]:
    job_id = str(job["id"])
    trial_params = dict(job.get("params") or {})
    trial_number = int(job.get("attempt") or job.get("trial_number") or 0)

    script_path = Path(workspace) / "train.py"
    output_dir = Path(workspace) / "outputs"
    output_dir.mkdir(parents=True, exist_ok=True)
    log_path = output_dir / "train.log"

    script_path.write_text(str(job["code_string"]), encoding="utf-8")

    returncode, metric = _run_training_subprocess(
        workspace,
        str(log_path),
        trial_params=trial_params,
        trial_number=trial_number,
    )

    meta = {
        "job_id": job_id,
        "trial_number": trial_number,
        "trial_params": trial_params,
    }
    if returncode != 0:
        return False, None, f"Training exited with code {returncode}", [], meta
    if metric is None:
        return False, None, "No METRIC=<float> found in stdout", [], meta

    artifacts = [
        str(path)
        for path in sorted(output_dir.iterdir())
        if path.is_file() and path.suffix.lower() in ALLOWED_ARTIFACT_EXTS
    ]
    return True, metric, None, artifacts, meta
