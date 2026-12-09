import json
import os
import re
import subprocess
import sys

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
    workspace_path: str, output_dir: str, trial_params: dict, trial_number: int
) -> dict[str, str]:
    """Build an allow-listed environment for the trial subprocess."""
    env: dict[str, str] = {}
    for key in ("PATH", "SYSTEMROOT", "TEMP", "TMP"):
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    env["DATA_PATH"] = workspace_path
    env["OUTPUT_DIR"] = output_dir
    env["JANUS_TRIAL_PARAMS"] = json.dumps(trial_params or {})
    env["JANUS_TRIAL_NUMBER"] = str(trial_number)
    return env


def _run_training_subprocess(
    workspace: str, log_path: str, trial_params: dict, trial_number: int
):
    workspace_path = os.path.abspath(workspace)
    output_dir = os.path.join(workspace_path, "outputs")
    os.makedirs(output_dir, exist_ok=True)

    env = _build_trial_env(workspace_path, output_dir, trial_params, trial_number)

    # Use the same interpreter running the watcher to avoid env/venv mismatch.
    python_executable = os.getenv("JANUS_PYTHON_EXECUTABLE") or sys.executable
    process = subprocess.Popen(
        [python_executable, "train.py"],
        cwd=workspace_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    last_metric = None
    with open(log_path, "w", encoding="utf-8") as log_file:
        stdout_stream = process.stdout or []
        for line in stdout_stream:
            print(line.rstrip())
            log_file.write(line)
            match = METRIC_PATTERN.search(line)
            if match:
                try:
                    last_metric = float(match.group(1))
                except ValueError:
                    pass

    process.wait()
    return process.returncode, last_metric


def run_single_trial(job: dict, workspace: str):
    job_id = str(job["id"])
    trial_params = job.get("params") or {}
    trial_number = int(job.get("attempt") or job.get("trial_number") or 0)

    script_path = os.path.join(workspace, "train.py")
    output_dir = os.path.join(workspace, "outputs")
    os.makedirs(output_dir, exist_ok=True)
    log_path = os.path.join(output_dir, "train.log")

    with open(script_path, "w", encoding="utf-8") as f:
        f.write(job["code_string"])

    returncode, metric = _run_training_subprocess(
        workspace,
        log_path,
        trial_params=trial_params,
        trial_number=trial_number,
    )

    if returncode != 0:
        return (
            False,
            None,
            f"Training exited with code {returncode}",
            [],
            {
                "job_id": job_id,
                "trial_number": trial_number,
                "trial_params": trial_params,
            },
        )

    if metric is None:
        return (
            False,
            None,
            "No METRIC=<float> found in stdout",
            [],
            {
                "job_id": job_id,
                "trial_number": trial_number,
                "trial_params": trial_params,
            },
        )

    artifacts = []
    if os.path.isdir(output_dir):
        for name in os.listdir(output_dir):
            path = os.path.join(output_dir, name)
            ext = os.path.splitext(name)[1].lower()
            if os.path.isfile(path) and ext in ALLOWED_ARTIFACT_EXTS:
                artifacts.append(path)
    return (
        True,
        metric,
        None,
        artifacts,
        {
            "job_id": job_id,
            "trial_number": trial_number,
            "trial_params": trial_params,
        },
    )
