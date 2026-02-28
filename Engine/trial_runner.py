import os
import re
import json
import subprocess
import sys
import optuna

# Add project root (JanusForge) to Python path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../../")))

from dotenv import load_dotenv
from pathlib import Path

current = Path(__file__).resolve()

env_loaded = False
for parent in current.parents:
    env_file = parent / ".env"
    if env_file.exists():
        load_dotenv(env_file)
        env_loaded = True
        break

if not env_loaded:
    raise Exception("[ENV] .env file not found in project tree.")

DB = os.getenv("SUPABASE_URI")
if not DB:
    raise Exception("[DB ERROR] SUPABASE_URI missing.")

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


def _run_training_subprocess(
    workspace: str, log_path: str, trial_params: dict, trial_number: int
):
    workspace_path = os.path.abspath(workspace)
    output_dir = os.path.join(workspace_path, "outputs")
    os.makedirs(output_dir, exist_ok=True)

    env = os.environ.copy()
    env["DATA_PATH"] = workspace_path
    env["OUTPUT_DIR"] = output_dir
    env["JANUS_TRIAL_PARAMS"] = json.dumps(trial_params or {})
    env["JANUS_TRIAL_NUMBER"] = str(trial_number)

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


def _suggest_hyperparameters(trial: optuna.trial.Trial) -> dict:
    return {
        "lr": trial.suggest_float("lr", 1e-4, 5e-2, log=True),
        "epochs": trial.suggest_int("epochs", 40, 140),
        "hidden_dim": trial.suggest_categorical("hidden_dim", [2, 4, 8, 16]),
        "batch_size": trial.suggest_categorical("batch_size", [4, 8, 16]),
    }


def run_single_trial(job: dict, workspace: str):
    job_id = str(job["id"])
    study_name = job.get("optuna_study") or f"job_{job_id}_study"
    direction = str(job.get("hpo_direction") or "maximize").strip().lower()
    if direction not in {"minimize", "maximize"}:
        direction = "maximize"

    study = optuna.create_study(
        study_name=study_name,
        storage=DB,
        direction=direction,
        load_if_exists=True,
    )

    trial = study.ask()
    trial.set_user_attr("job_id", job_id)
    job_kind = str(job.get("job_kind") or "SINGLE")
    trial_params = _suggest_hyperparameters(trial) if job_kind == "HPO_TRIAL" else {}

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
        trial_number=trial.number,
    )

    if returncode != 0:
        study.tell(trial, state=optuna.trial.TrialState.FAIL)
        return (
            False,
            None,
            f"Training exited with code {returncode}",
            [],
            {
                "study_name": study_name,
                "trial_number": trial.number,
                "trial_params": trial_params,
            },
        )

    if metric is None:
        study.tell(trial, state=optuna.trial.TrialState.FAIL)
        return (
            False,
            None,
            "No METRIC=<float> found in stdout",
            [],
            {
                "study_name": study_name,
                "trial_number": trial.number,
                "trial_params": trial_params,
            },
        )

    study.tell(trial, metric)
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
            "study_name": study_name,
            "trial_number": trial.number,
            "trial_params": trial_params,
        },
    )
