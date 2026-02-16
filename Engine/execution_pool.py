import multiprocessing
import sys
import os

# Add project root (JanusForge) to Python path
sys.path.append(
    os.path.abspath(os.path.join(os.path.dirname(__file__), "../../"))
)

from Engine.trial_runner import run_trials


class ExecutionPool:

    def __init__(self, slots, worker):

        self.slots = slots
        self.worker = worker
        self.processes = []
        self.running = False

    def start(self, job_id, code, workspace):

        # Prevent accidental double start
        if self.running:
            print(f"[POOL {self.worker}] Already running.")
            return

        self.running = True

        print(f"[POOL {self.worker}] Starting {self.slots} processes")

        for i in range(self.slots):

            p = multiprocessing.Process(
                target=run_trials,
                args=(job_id, code, workspace),
                daemon=True
            )

            p.start()

            print(f"[POOL {self.worker}] Started process {i+1}/{self.slots}")

            self.processes.append(p)

    def stop(self):

        print(f"[POOL {self.worker}] Stopping processes")

        for p in self.processes:
            if p.is_alive():
                p.terminate()

        self.processes.clear()
        self.running = False
