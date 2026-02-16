import time
import threading
import sys
import os

# Add project root (JanusForge) to Python path
sys.path.append(
    os.path.abspath(os.path.join(os.path.dirname(__file__), "../../"))
)

from Engine.job_manager import fetch_jobs, lock_job
from Engine.dataset_handler import download_dataset
from Engine.execution_pool import ExecutionPool
from Engine.heartbeat import start_heartbeat


class JobWatcher:

    def __init__(self, hw, slots, worker):
        self.hw = hw
        self.slots = slots
        self.worker = worker

        # track running jobs
        self.active_pools = {}

    def compatible(self, job):

        # GPU filtering
        if job["vram_tag"] == "HIGH" and not self.hw["gpu_available"]:
            return False

        return True

    def watch(self):

        print("[WATCHER] Polling started")

        while True:

            jobs = fetch_jobs()

            for job in jobs:

                jid = job["id"]

                # ---------------------------------
                # IMPORTANT: skip already running
                # ---------------------------------
                if jid in self.active_pools:
                    continue

                # ---------------------------------
                # hardware compatibility
                # ---------------------------------
                if not self.compatible(job):
                    continue

                # ---------------------------------
                # distributed lock (atomic)
                # ---------------------------------
                locked = lock_job(jid, self.worker)

                if not locked:
                    continue

                print(f"[WATCHER] Accepted job {jid}")

                # ---------------------------------
                # download dataset ONCE
                # ---------------------------------
                workspace = download_dataset(
                    jid,
                    job["dataset_url"]
                )

                # ---------------------------------
                # start execution pool
                # ---------------------------------
                pool = ExecutionPool(self.slots, self.worker)

                pool.start(
                    jid,
                    job["code_string"],
                    workspace
                )

                # ---------------------------------
                # start heartbeat thread
                # ---------------------------------
                hb_thread = threading.Thread(
                    target=start_heartbeat,
                    args=(jid, self.worker),
                    daemon=True
                )

                hb_thread.start()

                # mark active
                self.active_pools[jid] = pool

            time.sleep(3)
