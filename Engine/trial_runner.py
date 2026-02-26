import os
import re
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


def _run_training_subprocess(workspace: str):
    workspace_path = os.path.abspath(workspace)
    env = os.environ.copy()
    env["DATA_PATH"] = workspace_path

    process = subprocess.Popen(
        ["python", "train.py"],
        cwd=workspace_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    last_metric = None
    for line in process.stdout:
        print(line.rstrip())
        match = METRIC_PATTERN.search(line)
        if match:
            try:
                last_metric = float(match.group(1))
            except ValueError:
                pass

    process.wait()
    return process.returncode, last_metric


def run_single_trial(job_id: str, code: str, workspace: str):
    study_name = f"job_{job_id}_study"
    study = optuna.create_study(study_name=study_name, storage=DB, load_if_exists=True)

    trial = study.ask()
    script_path = os.path.join(workspace, "train.py")

    with open(script_path, "w") as f:
        f.write(code)

    returncode, metric = _run_training_subprocess(workspace)

    if returncode != 0:
        study.tell(trial, state=optuna.trial.TrialState.FAIL)
        return False, None, f"Training exited with code {returncode}"

    if metric is None:
        study.tell(trial, state=optuna.trial.TrialState.FAIL)
        return False, None, "No METRIC=<float> found in stdout"

    study.tell(trial, metric)
    return True, metric, None
