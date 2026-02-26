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
    def __init__(self, hw, worker_name, client, stop_event=None, state_callback=None):
        self.hw = hw
        self.worker_name = worker_name
        self.client = client
        self.stop_event = stop_event
        self.state_callback = state_callback
        self.last_presence_push = 0.0

    def _emit(self, **state):
        if self.state_callback:
            self.state_callback(state)

    def _cleanup_workspace(self, workspace):
        if workspace and os.path.exists(workspace):
            shutil.rmtree(workspace, ignore_errors=True)

    def _refresh_idle_presence(self):
        # Keep worker roster state fresh even when no job is running.
        now = time.time()
        if now - self.last_presence_push < 10:
            return
        self.client.worker_presence(participating=True, current_job_id=None, online=True, hw=self.hw)
        self.last_presence_push = now

    def _run_one_job(self, job):
        job_id = job["id"]
        workspace = None
        hb_thread = None
        stop_event = None
        self._emit(current_job_id=job_id, phase="RUNNING", message=f"Running job {job_id}")

        try:
            workspace = download_dataset(job_id, job["dataset_url"])
            hb_thread, stop_event = spawn_heartbeat_thread(
                self.client,
                job_id,
                on_heartbeat=lambda: self._emit(last_heartbeat=time.time())
            )
            self.client.worker_presence(participating=True, current_job_id=job_id, online=True, hw=self.hw)

            ok, metric, error, artifacts = run_single_trial(
                job_id=job_id,
                code=job["code_string"],
                workspace=workspace
            )

            if ok:
                try:
                    self.client.upload_job_result(
                        job_id=job_id,
                        metric=metric,
                        summary="Training completed successfully.",
                        artifact_paths=artifacts,
                    )
                except Exception as exc:
                    print(f"[WATCHER {self.worker_name}] Result upload failed: {exc}")
                self.client.complete_job(job_id)
                self._emit(phase="COMPLETED", last_metric=metric, message=f"Completed {job_id}")
                print(f"[WATCHER {self.worker_name}] Job {job_id} complete, METRIC={metric}")
            else:
                fail = self.client.fail_job(job_id, error)
                self._emit(
                    phase="FAILED",
                    message=f"Failed {job_id}: {fail['status']} retry={fail['retry_count']}/{fail['max_retries']}"
                )
                print(
                    f"[WATCHER {self.worker_name}] Job {job_id} failed -> "
                    f"{fail['status']} (retry={fail['retry_count']}/{fail['max_retries']})"
                )

        except Exception as e:
            fail = self.client.fail_job(job_id, str(e))
            self._emit(
                phase="ERROR",
                message=f"Error {job_id}: {fail['status']} retry={fail['retry_count']}/{fail['max_retries']}"
            )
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
            self.client.worker_presence(participating=True, current_job_id=None, online=True, hw=self.hw)
            self._emit(current_job_id=None, phase="IDLE", message="Idle")

    def watch(self):
        print(f"[WATCHER {self.worker_name}] Polling started")

        while not (self.stop_event and self.stop_event.is_set()):
            try:
                job = self.client.get_job(self.hw["vram_gb"])
                if not job:
                    self._refresh_idle_presence()
                    self._emit(phase="IDLE", message="Polling for jobs")
                    if self.stop_event:
                        self.stop_event.wait(3)
                    else:
                        time.sleep(3)
                    continue

                print(f"[WATCHER {self.worker_name}] Accepted job {job['id']}")
                self._run_one_job(job)

            except Exception as e:
                self._emit(phase="ERROR", message=f"Polling error: {e}")
                print(f"[WATCHER {self.worker_name}] Polling error: {e}")
                if self.stop_event:
                    self.stop_event.wait(3)
                else:
                    time.sleep(3)
