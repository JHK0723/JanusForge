"""Unit tests for long polling, jittered backoff, and lease handling (Task B6)."""

from __future__ import annotations

import random
import threading
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from Backend.mock.worker_api import (
    CURRENT_ATTEMPT,
    LEASE_LOST_TRIAL_ID,
    TRIAL_ID,
    WORKER_ID,
    WORKER_TOKEN,
)
from Engine.backend_client import BackendClient, LeaseLostError, StaleAttemptError
from Engine.config import WorkerSettings
from Engine.executor import TrialExecutionResult, execute_trial
from Engine.hardware import HardwareInfo
from Engine.heartbeat import compute_heartbeat_interval
from Engine.worker_service import (
    WorkerService,
    compute_error_backoff,
    compute_idle_backoff,
)
from tests.unit.engine.test_worker_protocol import _mock_session


def _settings(tmp_path: Path) -> WorkerSettings:
    return WorkerSettings(
        api_url="http://mock.local",
        enrolment_token=None,
        worker_token=WORKER_TOKEN,
        workspace_dir=tmp_path / "workspace",
        max_slots=2,
    )


def _hw() -> HardwareInfo:
    return {"cpu_cores": 4, "ram_gb": 8.0, "gpus": []}


def test_idle_and_error_backoff_are_bounded_and_jittered() -> None:
    rng = random.Random(42)  # noqa: S311
    idle_1 = compute_idle_backoff(1, base_s=0.5, max_s=4.0, rng=rng)
    idle_4 = compute_idle_backoff(4, base_s=0.5, max_s=4.0, rng=rng)
    idle_10 = compute_idle_backoff(10, base_s=0.5, max_s=4.0, rng=rng)
    assert 0.25 <= idle_1 <= 0.5
    assert 2.0 <= idle_4 <= 4.0
    assert 2.0 <= idle_10 <= 4.0

    err_1 = compute_error_backoff(1, base_s=1.0, max_s=10.0, rng=rng)
    err_3 = compute_error_backoff(3, base_s=1.0, max_s=10.0, rng=rng)
    err_10 = compute_error_backoff(10, base_s=1.0, max_s=10.0, rng=rng)
    assert 1.0 <= err_1 <= 1.25
    assert 4.0 <= err_3 <= 4.5
    assert 10.0 <= err_10 <= 10.5


def test_compute_heartbeat_interval_scales_with_lease_expiry() -> None:
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    assert compute_heartbeat_interval(
        (now + timedelta(seconds=9)).isoformat().replace("+00:00", "Z"),
        max_interval_s=15.0,
        now=now,
    ) == pytest.approx(3.0)
    assert compute_heartbeat_interval(
        (now + timedelta(seconds=120)).isoformat(),
        max_interval_s=15.0,
        now=now,
    ) == pytest.approx(15.0)
    assert compute_heartbeat_interval(
        (now + timedelta(seconds=0.3)).isoformat(),
        max_interval_s=15.0,
        min_interval_s=0.5,
        now=now,
    ) == pytest.approx(0.5)
    assert compute_heartbeat_interval("not-a-date", max_interval_s=15.0, now=now) == 15.0
    assert compute_heartbeat_interval(None, max_interval_s=15.0, now=now) == 15.0


def test_run_loop_long_polls_and_backs_off_with_jitter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = BackendClient(settings=_settings(tmp_path), session=_mock_session())
    client.worker_id = str(WORKER_ID)
    service = WorkerService(settings=_settings(tmp_path), client=client, hardware=_hw())

    waits_seen: list[int] = []
    delays_seen: list[float] = []
    calls = 0

    def fake_run_once(*, claim_wait_s: int = 20) -> bool:
        nonlocal calls
        calls += 1
        waits_seen.append(claim_wait_s)
        if calls <= 2:
            return False
        if calls == 3:
            raise RuntimeError("transient 503")
        service.stop_event.set()
        return True

    monkeypatch.setattr(service, "run_once", fake_run_once)

    def fake_wait(delay: float | None = None) -> bool:
        delays_seen.append(float(delay or 0.0))
        return False

    monkeypatch.setattr(service.stop_event, "wait", fake_wait)

    service._run_loop(claim_wait_s=25)

    assert waits_seen == [25, 25, 25, 25]
    assert len(delays_seen) == 3
    assert 0.125 <= delays_seen[0] <= 0.25
    assert 0.25 <= delays_seen[1] <= 0.5
    assert 1.0 <= delays_seen[2] <= 1.25


def test_claim_wait_is_clamped_to_api_max(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = BackendClient(settings=_settings(tmp_path), session=_mock_session())
    client.worker_id = str(WORKER_ID)
    seen_wait: list[int] = []

    def fake_claim(slots_free: int, wait: int = 0) -> None:
        del slots_free
        seen_wait.append(wait)
        return None

    monkeypatch.setattr(client, "claim_trial", fake_claim)
    service = WorkerService(settings=_settings(tmp_path), client=client, hardware=_hw())

    assert service.run_once(claim_wait_s=120) is False
    assert service.run_once(claim_wait_s=-5) is False
    assert seen_wait == [60, 0]


def test_lease_lost_heartbeat_aborts_trial_and_discards_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _settings(tmp_path)
    client = BackendClient(settings=settings, session=_mock_session())
    client.worker_id = str(WORKER_ID)

    # Return LEASE_LOST_TRIAL_ID so the mock heartbeat replies 409 lease_lost.
    monkeypatch.setattr(
        client,
        "claim_trial",
        lambda slots_free, wait=0: {
            "trial_id": str(LEASE_LOST_TRIAL_ID),
            "attempt": CURRENT_ATTEMPT,
            "lease_expires_at": "2026-01-01T00:00:00Z",
            "study_id": "33333333-3333-4333-8333-333333333333",
            "params": {"lr": 0.01},
            "seed": 42,
            "code_ref": {"kind": "storage", "path": "studies/s/code.zip"},
            "dataset_ref": {"kind": "url", "url": "https://example.com/d.csv"},
            "requirements": {"min_vram_gb": 0, "min_ram_gb": 1, "requires_gpu": False},
            "image": "janusforge/python-cpu:3.12",
            "limits": {"cpus": 1, "memory_gb": 1, "timeout_s": 30},
        },
    )

    uploads: list[str] = []
    reports: list[dict[str, Any]] = []

    def fake_upload(*_a: Any, **_kw: Any) -> str:
        uploads.append("called")
        return ""

    monkeypatch.setattr(client, "upload_artifact", fake_upload)
    monkeypatch.setattr(client, "report_result", lambda *_a, **kw: reports.append(kw))

    def long_executor(
        assignment: Mapping[str, Any],
        workspace: Path,
        hardware: HardwareInfo,
        *,
        cancel_event: threading.Event | None = None,
        dataset_sha256: str = "",
    ) -> TrialExecutionResult:
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "train.py").write_text(
            "import time\nfor _ in range(100):\n    time.sleep(0.05)\nprint('METRIC=1.0')\n",
            encoding="utf-8",
        )
        return execute_trial(
            assignment,
            workspace,
            hardware,
            cancel_event=cancel_event,
            dataset_sha256=dataset_sha256,
            allow_host_exec=True,
        )

    service = WorkerService(
        settings=settings,
        client=client,
        hardware=_hw(),
        executor=long_executor,
        dataset_fetcher=lambda _ref, _ws: "abc",
        heartbeat_interval_s=0.05,
    )
    assert service.run_once(claim_wait_s=0) is True
    assert uploads == []
    assert reports == []
    assert service.get_state()["phase"] == "FENCED"
    assert not (
        settings.workspace_dir / f"trial_{LEASE_LOST_TRIAL_ID}_attempt_{CURRENT_ATTEMPT}"
    ).exists()


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: StaleAttemptError(409, "stale_attempt", "stale"),
        lambda: LeaseLostError(409, "lease_lost", "lease lost"),
    ],
)
def test_fencing_during_upload_or_report_discards_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exc_factory: Any,
) -> None:
    settings = _settings(tmp_path)
    client = BackendClient(settings=settings, session=_mock_session())
    client.worker_id = str(WORKER_ID)

    def executor(
        assignment: Mapping[str, Any],
        workspace: Path,
        hardware: HardwareInfo,
        *,
        cancel_event: threading.Event | None = None,
        dataset_sha256: str = "",
    ) -> TrialExecutionResult:
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "train.py").write_text("print('METRIC=0.7')\n", encoding="utf-8")
        return execute_trial(
            assignment,
            workspace,
            hardware,
            cancel_event=cancel_event,
            dataset_sha256=dataset_sha256,
            allow_host_exec=True,
        )

    monkeypatch.setattr(
        client, "upload_artifact", lambda *_a, **_kw: (_ for _ in ()).throw(exc_factory())
    )
    reports: list[dict[str, Any]] = []
    monkeypatch.setattr(client, "report_result", lambda *_a, **kw: reports.append(kw))

    service = WorkerService(
        settings=settings,
        client=client,
        hardware=_hw(),
        executor=executor,
        dataset_fetcher=lambda _ref, _ws: "abc",
        heartbeat_interval_s=60.0,
    )
    assert service.run_once(claim_wait_s=0) is True
    assert reports == []
    assert service.get_state()["phase"] == "FENCED"
    assert not (settings.workspace_dir / f"trial_{TRIAL_ID}_attempt_{CURRENT_ATTEMPT}").exists()
