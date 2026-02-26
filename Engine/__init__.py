import threading
import time

from Engine.backend_client import BackendClient
from Engine.hardware import detect_hardware
from Engine.job_watcher import JobWatcher


class WorkerService:
    def __init__(self):
        self.client = BackendClient()
        self.hw = detect_hardware()
        self.worker_id = None
        self.thread = None
        self.stop_event = threading.Event()
        self.state_lock = threading.Lock()
        self.state = {
            "running": False,
            "participating": False,
            "worker_id": None,
            "current_job_id": None,
            "phase": "INIT",
            "message": "Not started",
            "last_heartbeat": None,
            "last_metric": None,
            "hardware": self.hw,
        }

    def _set_state(self, **kwargs):
        with self.state_lock:
            self.state.update(kwargs)

    def _watcher_state_callback(self, payload):
        self._set_state(**payload)

    def start(self):
        if self.thread and self.thread.is_alive():
            return

        self.stop_event.clear()
        self.worker_id = self.client.login_worker()
        self.client.register_worker(self.hw)
        self.client.worker_presence(participating=True, current_job_id=None, online=True, hw=self.hw)
        self._set_state(
            running=True,
            participating=True,
            worker_id=self.worker_id,
            phase="IDLE",
            message="Connected and polling",
        )

        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()

    def _run_loop(self):
        watcher = JobWatcher(
            self.hw,
            f"worker:{self.worker_id[:8]}",
            self.client,
            stop_event=self.stop_event,
            state_callback=self._watcher_state_callback
        )
        watcher.watch()
        self._set_state(
            running=False,
            participating=False,
            current_job_id=None,
            phase="STOPPED",
            message="Stopped"
        )
        try:
            self.client.worker_presence(participating=False, current_job_id=None, online=False, hw=self.hw)
        except Exception:
            pass

    def stop(self, timeout=90):
        self.stop_event.set()
        self._set_state(participating=False, message="Stopping after current job")
        if self.thread:
            self.thread.join(timeout=timeout)
        if self.thread and self.thread.is_alive():
            self._set_state(message="Stop requested; worker will exit after current cycle")

    def get_state(self):
        with self.state_lock:
            return dict(self.state)

