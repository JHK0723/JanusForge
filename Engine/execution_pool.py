from multiprocessing import Process
import sys
import os

# Add project root (JanusForge) to Python path
sys.path.append(
    os.path.abspath(os.path.join(os.path.dirname(__file__), "../../"))
)
from Engine.trial_runner import run_trials

class ExecutionPool:

    def __init__(self,slots,worker):
        self.slots=slots
        self.worker=worker
        self.processes=[]

    def start(self,job_id,code,workspace):

        for i in range(self.slots):

            p=Process(target=run_trials,args=(job_id,code,workspace))
            p.daemon=True
            p.start()

            self.processes.append(p)

            print(f"[POOL {self.worker}] Started process {i+1}/{self.slots}")
