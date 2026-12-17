"""Worker service orchestrating registration, claiming, execution, and reporting."""

from __future__ import annotations

import logging
import random
import shutil
import socket
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

from Engine.backend_client import BackendClient, FencingError, UploadError
from Engine.config import WorkerSettings, load_settings
from Engine.dataset_handler import prepare_dataset
from Engine.executor import TrialExecutionResult, execute_trial
from Engine.hardware import HardwareInfo, calculate_slots, detect_hardware
from Engine.heartbeat import spawn_trial_heartbeat
from Engine.identity import load_identity, save_identity
from sandbox import is_docker_available

logger = logging.getLogger("janus.worker.service")


class TrialExecutor(Protocol):
    """Callable signature for executing a claimed trial."""

    def __call__(
        self,
        assignment: Mapping[str, Any],
        workspace: Path,
        hardware: HardwareInfo,
        *,
        cancel_event: threading.Event | None = None,
        dataset_sha256: str = "",
    ) -> TrialExecutionResult: ...


DatasetFetcher = Callable[[Mapping[str, Any] | None, Path], str]


class WorkerService:
    """Lifecycle manager for one JanusForge worker process."""

    def __init__(
        self,
        *,
        settings: WorkerSettings | None = None,
        client: BackendClient | None = None,
        hardware: HardwareInfo | None = None,
        worker_name: str | None = None,
        labels: Mapping[str, str] | None = None,
        executor: TrialExecutor = execute_trial,
        dataset_fetcher: DatasetFetcher = prepare_dataset,
        heartbeat_interval_s: float = 15.0,
        worker_heartbeat_interval_s: float = 10.0,
    ) -> None:
        self.settings = settings or load_settings()
        self.client = client or BackendClient(settings=self.settings)
        self.hw = hardware or detect_hardware()
        self.slots = calculate_slots(self.hw, max_slots=self.settings.max_slots)
        self.worker_name = worker_name or socket.gethostname() or "janus-worker"
        self.labels = dict(labels or {})
        self.executor = executor
        self.dataset_fetcher = dataset_fetcher
        self.heartbeat_interval_s = heartbeat_interval_s
        self.worker_heartbeat_interval_s = worker_heartbeat_interval_s

        self.worker_id: str | None = self.client.worker_id
        self.thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.state_lock = threading.Lock()
        self._last_worker_hb = 0.0
        self.state: dict[str, Any] = {
            "running": False,
            "worker_id": self.worker_id,
            "current_trial_id": None,
            "phase": "INIT",
            "message": "Not started",
            "last_heartbeat": None,
            "last_metric": None,
            "slots": self.slots,
            "hardware": self.hw,
        }

    def _set_state(self, **kwargs: Any) -> None:
        with self.state_lock:
            self.state.update(kwargs)

    def get_state(self) -> dict[str, Any]:
        with self.state_lock:
            return dict(self.state)

    def register(self) -> tuple[str, str]:
        """Register the worker using the configured enrolment token and persist identity."""
        worker_id, worker_token = self.client.register_worker(
            name=self.worker_name,
            hardware=self.hw,
            slots=self.slots,
            labels=self.labels,
        )
        save_identity(self.settings.workspace_dir, worker_id, worker_token)
        self.worker_id = worker_id
        self._set_state(worker_id=worker_id)
        return worker_id, worker_token

    def _ensure_registered(self) -> None:
        if self.client.worker_token and self.client.worker_id:
            self.worker_id = self.client.worker_id
            return

        saved = load_identity(self.settings.workspace_dir)
        if self.client.worker_token:
            if saved is not None and not self.client.worker_id:
                self.client.worker_id = saved.worker_id
                self.worker_id = saved.worker_id
                self._set_state(worker_id=saved.worker_id)
            return

        if saved is not None:
            self.client.worker_id = saved.worker_id
            self.client.worker_token = saved.worker_token
            self.worker_id = saved.worker_id
            self._set_state(worker_id=saved.worker_id)
            return

        if self.client.enrolment_token:
            self.register()
            return

        raise RuntimeError(
            "JANUS_ENROLMENT_TOKEN, JANUS_WORKER_TOKEN, or saved worker identity is required"
        )

    def _maybe_send_worker_heartbeat(self, slots_free: int) -> None:
        if not self.client.worker_id:
            return
        now = time.monotonic()
        if now - self._last_worker_hb < self.worker_heartbeat_interval_s:
            return
        try:
            self.client.worker_heartbeat(slots_free=slots_free, hardware=self.hw)
            self._last_worker_hb = now
            self._set_state(last_heartbeat=time.time())
        except Exception as exc:
            logger.warning("Worker heartbeat failed: %s", exc)

    def _process_trial(self, assignment: Mapping[str, Any]) -> None:
        trial_id = str(assignment["trial_id"])
        attempt = int(assignment["attempt"])
        workspace = self.settings.workspace_dir / f"trial_{trial_id}_attempt_{attempt}"

        self._set_state(
            current_trial_id=trial_id,
            phase="RUNNING",
            message=f"Running trial {trial_id} (attempt {attempt})",
        )

        cancel_event = threading.Event()
        fencing_errors: list[FencingError] = []

        def _on_fenced(exc: FencingError) -> None:
            fencing_errors.append(exc)
            cancel_event.set()

        hb_thread, hb_stop = spawn_trial_heartbeat(
            self.client,
            trial_id,
            attempt,
            interval_s=self.heartbeat_interval_s,
            on_heartbeat=lambda _exp: self._set_state(last_heartbeat=time.time()),
            on_fencing_error=_on_fenced,
        )
        stdout_path: Path | None = None

        try:
            dataset_sha256 = self.dataset_fetcher(assignment.get("dataset_ref"), workspace)
            if cancel_event.is_set() or fencing_errors:
                self._set_state(phase="FENCED", message=f"Discarded fenced trial {trial_id}")
                return

            result = self.executor(
                assignment,
                workspace,
                self.hw,
                cancel_event=cancel_event,
                dataset_sha256=dataset_sha256,
            )
            stdout_path = result.stdout_path

            if fencing_errors or result.aborted or cancel_event.is_set():
                self._set_state(phase="FENCED", message=f"Discarded fenced trial {trial_id}")
                return

            if not result.ok:
                self._report_failure(
                    trial_id=trial_id,
                    attempt=attempt,
                    error=result.error or "Trial failed",
                    gpu_seconds=result.gpu_seconds,
                )
                self._set_state(phase="FAILED", message=f"Trial {trial_id} failed")
                return

            uploaded_paths: list[str] = []
            try:
                for artifact in result.artifacts:
                    if cancel_event.is_set() or fencing_errors:
                        self._set_state(
                            phase="FENCED", message=f"Discarded fenced trial {trial_id}"
                        )
                        return
                    uploaded_paths.append(self.client.upload_artifact(trial_id, attempt, artifact))
            except FencingError as exc:
                logger.warning("Trial %s upload fenced (%s); discarding", trial_id, exc.code)
                self._set_state(phase="FENCED", message=f"Discarded fenced trial {trial_id}")
                return
            except (UploadError, OSError) as exc:
                # Never report SUCCEEDED if any required artifact failed to upload.
                self._report_failure(
                    trial_id=trial_id,
                    attempt=attempt,
                    error=f"Artifact upload failed: {exc}",
                    gpu_seconds=result.gpu_seconds,
                )
                self._set_state(
                    phase="FAILED",
                    message=f"Trial {trial_id} upload failed",
                )
                return

            if cancel_event.is_set() or fencing_errors:
                self._set_state(phase="FENCED", message=f"Discarded fenced trial {trial_id}")
                return

            try:
                self.client.report_result(
                    trial_id,
                    attempt=attempt,
                    status="SUCCEEDED",
                    metric=result.metric,
                    bundle=result.bundle,
                    gpu_seconds=result.gpu_seconds,
                    artifacts=uploaded_paths,
                )
                self._set_state(
                    phase="SUCCEEDED",
                    last_metric=result.metric,
                    message=f"Completed trial {trial_id}",
                )
            except FencingError as exc:
                logger.warning("Trial %s result fenced (%s); discarding", trial_id, exc.code)
                self._set_state(phase="FENCED", message=f"Discarded fenced trial {trial_id}")

        except FencingError as exc:
            logger.warning("Trial %s fenced (%s); discarding", trial_id, exc.code)
            self._set_state(phase="FENCED", message=f"Discarded fenced trial {trial_id}")
        except Exception as exc:
            if not cancel_event.is_set() and not fencing_errors:
                self._report_failure(
                    trial_id=trial_id,
                    attempt=attempt,
                    error=str(exc),
                    gpu_seconds=0.0,
                )
                self._set_state(phase="FAILED", message=f"Trial {trial_id} failed: {exc}")
        finally:
            hb_stop.set()
            hb_thread.join(timeout=2.0)
            shutil.rmtree(workspace, ignore_errors=True)
            if stdout_path is not None:
                stdout_path.unlink(missing_ok=True)
            self._set_state(current_trial_id=None)

    def _report_failure(
        self,
        *,
        trial_id: str,
        attempt: int,
        error: str,
        gpu_seconds: float,
    ) -> None:
        try:
            self.client.report_result(
                trial_id,
                attempt=attempt,
                status="FAILED",
                error=error[:10_000],
                gpu_seconds=gpu_seconds,
                artifacts=[],
            )
        except FencingError as exc:
            logger.warning("Trial %s failure report fenced (%s); ignoring", trial_id, exc.code)

    def run_once(self, *, claim_wait_s: int = 20) -> bool:
        """Run one claim-and-execute cycle. Returns True if a trial was claimed."""
        if self.executor is execute_trial and not is_docker_available():
            logger.error("Docker daemon is unavailable; skipping trial claim")
            self._set_state(
                phase="ERROR",
                message="Docker daemon unavailable; waiting before claiming",
            )
            return False
        self._maybe_send_worker_heartbeat(slots_free=self.slots)
        assignment = self.client.claim_trial(slots_free=self.slots, wait=claim_wait_s)
        if assignment is None:
            self._set_state(phase="IDLE", message="No queued trials")
            return False

        self._process_trial(assignment)
        self._maybe_send_worker_heartbeat(slots_free=self.slots)
        return True

    def start(self, *, claim_wait_s: int = 20) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self._ensure_registered()
        self._maybe_send_worker_heartbeat(slots_free=self.slots)
        self._set_state(
            running=True,
            worker_id=self.worker_id,
            phase="IDLE",
            message="Registered and polling",
        )
        self.thread = threading.Thread(
            target=self._run_loop,
            kwargs={"claim_wait_s": claim_wait_s},
            daemon=True,
        )
        self.thread.start()

    def _run_loop(self, *, claim_wait_s: int = 20) -> None:
        backoff_s = 1.0
        while not self.stop_event.is_set():
            try:
                claimed = self.run_once(claim_wait_s=claim_wait_s)
                backoff_s = 1.0
                if not claimed:
                    # Short jittered pause after empty claim before next long poll.
                    jitter = random.uniform(0.2, 0.8)  # noqa: S311
                    self.stop_event.wait(jitter)
            except Exception as exc:
                logger.exception("Worker loop error: %s", exc)
                self._set_state(phase="ERROR", message=f"Polling error: {exc}")
                jitter = random.uniform(0.0, 0.5)  # noqa: S311
                self.stop_event.wait(min(backoff_s, 30.0) + jitter)
                backoff_s = min(backoff_s * 2.0, 30.0)

        self._set_state(
            running=False,
            current_trial_id=None,
            phase="STOPPED",
            message="Stopped",
        )

    def stop(self, timeout: float = 90.0) -> None:
        self.stop_event.set()
        self._set_state(message="Stopping after current trial")
        if self.thread:
            self.thread.join(timeout=timeout)
        if self.thread and self.thread.is_alive():
            self._set_state(message="Stop requested; worker still finishing current cycle")
