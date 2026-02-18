import os
import shutil
import time
import sys

# Add project root (JanusForge) to Python path
sys.path.append(
    os.path.abspath(os.path.join(os.path.dirname(__file__), "../../"))
)

from Engine.dataset_handler import download_dataset
from Engine.heartbeat import spawn_heartbeat_thread
from Engine.trial_runner import run_single_trial


class JobWatcher:
    def __init__(self, hw, worker_name, client):
        self.hw = hw
        self.worker_name = worker_name
        self.client = client

    def _cleanup_workspace(self, workspace):
        if workspace and os.path.exists(workspace):
            shutil.rmtree(workspace, ignore_errors=True)

    def _run_one_job(self, job):
        job_id = job["id"]
        workspace = None
        hb_thread = None
        stop_event = None

        try:
            workspace = download_dataset(job_id, job["dataset_url"])
            hb_thread, stop_event = spawn_heartbeat_thread(self.client, job_id)

            ok, metric, error = run_single_trial(
                job_id=job_id,
                code=job["code_string"],
                workspace=workspace
            )

            if ok:
                self.client.complete_job(job_id)
                print(f"[WATCHER {self.worker_name}] Job {job_id} complete, METRIC={metric}")
            else:
                fail = self.client.fail_job(job_id, error)
                print(
                    f"[WATCHER {self.worker_name}] Job {job_id} failed -> "
                    f"{fail['status']} (retry={fail['retry_count']}/{fail['max_retries']})"
                )

        except Exception as e:
            fail = self.client.fail_job(job_id, str(e))
            print(
                f"[WATCHER {self.worker_name}] Job {job_id} error -> "
                f"{fail['status']} (retry={fail['retry_count']}/{fail['max_retries']})"
            )
        finally:
            if stop_event:
                stop_event.set()
            if hb_thread:
                hb_thread.join(timeout=2)
            self._cleanup_workspace(workspace)

    def watch(self):
        print(f"[WATCHER {self.worker_name}] Polling started")

        while True:
            try:
                job = self.client.get_job(self.hw["vram_gb"])
                if not job:
                    time.sleep(3)
                    continue

                print(f"[WATCHER {self.worker_name}] Accepted job {job['id']}")
                self._run_one_job(job)

            except Exception as e:
                print(f"[WATCHER {self.worker_name}] Polling error: {e}")
                time.sleep(3)
