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
from Engine.heartbeat import compute_heartbeat_interval, spawn_trial_heartbeat
from Engine.identity import load_identity, save_identity
from sandbox import is_docker_available

logger = logging.getLogger("janus.worker.service")
_MAX_CLAIM_WAIT_S = 60


def compute_idle_backoff(
    consecutive_empty: int,
    *,
    base_s: float = 0.25,
    max_s: float = 5.0,
    rng: random.Random | None = None,
) -> float:
    """Return jittered backoff delay after empty long-poll responses."""
    step = max(1, consecutive_empty)
    cap = min(max_s, base_s * (2 ** (step - 1)))
    rand = rng if rng is not None else random
    return float(cap * (0.5 + 0.5 * rand.random()))


def compute_error_backoff(
    consecutive_errors: int,
    *,
    base_s: float = 1.0,
    max_s: float = 30.0,
    rng: random.Random | None = None,
) -> float:
    """Return exponential backoff with jitter after transient polling errors."""
    step = max(1, consecutive_errors)
    cap = min(max_s, base_s * (2 ** (step - 1)))
    rand = rng if rng is not None else random
    return float(cap + rand.uniform(0.0, min(0.5, cap * 0.25)))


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
        self._docker_down_logged = False
        self._last_poll_waited = False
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

        hb_interval = compute_heartbeat_interval(
            assignment.get("lease_expires_at"),
            max_interval_s=self.heartbeat_interval_s,
        )
        hb_thread, hb_stop = spawn_trial_heartbeat(
            self.client,
            trial_id,
            attempt,
            interval_s=hb_interval,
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
            self._last_poll_waited = False
            if not self._docker_down_logged:
                logger.error("Docker daemon is unavailable; skipping trial claim")
                self._docker_down_logged = True
            self._set_state(
                phase="ERROR",
                message="Docker daemon unavailable; waiting before claiming",
            )
            return False
        if self._docker_down_logged:
            logger.info("Docker daemon is available again")
            self._docker_down_logged = False
        wait_s = max(0, min(_MAX_CLAIM_WAIT_S, claim_wait_s))
        self._maybe_send_worker_heartbeat(slots_free=self.slots)
        assignment = self.client.claim_trial(slots_free=self.slots, wait=wait_s)
        if assignment is None:
            self._last_poll_waited = wait_s > 0
            self._set_state(phase="IDLE", message="No queued trials")
            return False

        self._last_poll_waited = False
        self._maybe_send_worker_heartbeat(slots_free=max(0, self.slots - 1))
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
        consecutive_empty = 0
        consecutive_errors = 0
        while not self.stop_event.is_set():
            try:
                claimed = self.run_once(claim_wait_s=claim_wait_s)
                consecutive_errors = 0
                if claimed:
                    consecutive_empty = 0
                else:
                    consecutive_empty += 1
                    if not self._last_poll_waited:
                        delay = compute_idle_backoff(consecutive_empty)
                        self.stop_event.wait(delay)
            except Exception as exc:
                consecutive_errors += 1
                logger.exception("Worker loop error: %s", exc)
                self._set_state(phase="ERROR", message=f"Polling error: {exc}")
                delay = compute_error_backoff(consecutive_errors)
                self.stop_event.wait(delay)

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
