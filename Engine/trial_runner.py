import sys
import os
import subprocess
import time
import optuna

# ------------------------------------------------------
# Add project root (JanusForge) to Python path
# ------------------------------------------------------
sys.path.append(
    os.path.abspath(os.path.join(os.path.dirname(__file__), "../../"))
)

# ------------------------------------------------------
# AUTO LOAD .ENV (works from any folder)
# ------------------------------------------------------
from dotenv import load_dotenv
from pathlib import Path

current = Path(__file__).resolve()

env_loaded = False

for parent in current.parents:
    env_file = parent / ".env"
    if env_file.exists():
        load_dotenv(env_file)
        print(f"[ENV] Loaded .env from: {env_file}")
        env_loaded = True
        break

if not env_loaded:
    raise Exception("[ENV] .env file not found in project tree.")

# ------------------------------------------------------
# DATABASE CONNECTION (Supabase PostgreSQL)
# ------------------------------------------------------
DB = os.getenv("SUPABASE_URI")   # keep your naming

print("[DB] SUPABASE_URI =", DB)

if not DB:
    raise Exception(
        "[DB ERROR] SUPABASE_URI missing.\n"
        "Add PostgreSQL connection string to .env"
    )

# ------------------------------------------------------
# MAIN WORKER FUNCTION
# ------------------------------------------------------

def run_trials(job_id: str, code: str, workspace: str):

    study_name = f"job_{job_id}_study"

    print(f"[WORKER] Connecting to study: {study_name}")

    study = optuna.create_study(
        study_name=study_name,
        storage=DB,
        load_if_exists=True
    )

    print("[WORKER] Study ready.")

    while True:

        try:
            trial = study.ask()
        except Exception as e:
            print("[WORKER] No trials available, waiting...", e)
            time.sleep(3)
            continue

        # --------------------------------------------------
        # Write training script dynamically
        # --------------------------------------------------
        script_path = os.path.join(workspace, "train.py")

        with open(script_path, "w") as f:
            f.write(code)

        env = os.environ.copy()
        env["DATA_PATH"] = workspace

        print("[WORKER] Running trial...")

        process = subprocess.Popen(
            ["python", "train.py"],
            cwd=workspace,
            env=env
        )

        process.wait()

        # --------------------------------------------------
        # IMPORTANT: check exit status
        # --------------------------------------------------
        if process.returncode != 0:
            print("[WORKER] Trial failed — skipping result.")
            study.tell(trial, state=optuna.trial.TrialState.FAIL)
            continue

        # --------------------------------------------------
        # Report result (dummy score for now)
        # --------------------------------------------------
        result = 0.5

        study.tell(trial, result)

        print("[WORKER] Trial completed.")
