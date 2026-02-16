import sys
import os

# Add project root (JanusForge) to Python path
sys.path.append(
    os.path.abspath(os.path.join(os.path.dirname(__file__), "../../"))
)

import optuna, subprocess, os, time

DB=os.getenv("DATABASE_URL")

def run_trials(job_id,code,workspace):

    study=optuna.load_study(
        study_name=f"job_{job_id}_study",
        storage=DB
    )

    while True:
        try:
            trial=study.ask()
        except:
            time.sleep(3)
            continue

        script=f"{workspace}/train.py"
        with open(script,"w") as f:
            f.write(code)

        env=os.environ.copy()
        env["DATA_PATH"]=workspace

        p=subprocess.Popen(["python","train.py"],cwd=workspace,env=env)
        p.wait()

        study.tell(trial,0.5)
