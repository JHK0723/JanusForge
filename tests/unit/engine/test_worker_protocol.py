"""Unit and live-mock smoke tests for the v1 worker protocol (Task B2)."""

from __future__ import annotations

import socket
import threading
import time
import zipfile
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
import requests
import uvicorn
from fastapi.testclient import TestClient

from Backend.mock.worker_api import (
    CURRENT_ATTEMPT,
    ENROLMENT_TOKEN,
    LEASE_LOST_TRIAL_ID,
    TRIAL_ID,
    WORKER_ID,
    WORKER_TOKEN,
)
from Backend.mock.worker_api import app as mock_app
from Engine.backend_client import (
    BackendClient,
    ForbiddenError,
    LeaseLostError,
    NotFoundError,
    StaleAttemptError,
    UnauthorizedError,
    UploadError,
)
from Engine.config import WorkerSettings
from Engine.dataset_handler import prepare_dataset
from Engine.executor import TrialExecutionResult, execute_trial
from Engine.hardware import HardwareInfo
from Engine.worker_service import WorkerService


class _TestClientAdapter(requests.adapters.BaseAdapter):
    """Requests adapter routing HTTP calls directly to FastAPI TestClient."""

    def __init__(self, client: TestClient) -> None:
        super().__init__()
        self._client = client

    def send(
        self,
        request: requests.PreparedRequest,
        stream: bool = False,
        timeout: float | tuple[float, float] | tuple[float, None] | None = None,
        verify: bool | str = True,
        cert: bytes | str | tuple[bytes | str, bytes | str] | None = None,
        proxies: Mapping[str, str] | None = None,
    ) -> requests.Response:
        del stream, timeout, verify, cert, proxies
        body = request.body
        if body is not None and not isinstance(body, bytes | str):
            body = body.read()
        asgi_resp = self._client.request(
            method=request.method or "GET",
            url=request.path_url,
            headers=dict(request.headers),
            content=body,
        )
        resp = requests.Response()
        resp.status_code = asgi_resp.status_code
        resp.headers.update(asgi_resp.headers)
        resp._content = asgi_resp.content
        resp.url = request.url or ""
        resp.request = request
        return resp

    def close(self) -> None:
        pass


def _mock_session() -> requests.Session:
    session = requests.Session()
    adapter = _TestClientAdapter(TestClient(mock_app))
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def _make_settings(
    tmp_path: Path,
    *,
    api_url: str = "http://mock.local",
    enrolment_token: str | None = ENROLMENT_TOKEN,
    worker_token: str | None = WORKER_TOKEN,
) -> WorkerSettings:
    return WorkerSettings(
        api_url=api_url,
        enrolment_token=enrolment_token,
        worker_token=worker_token,
        workspace_dir=tmp_path / "workspace",
        max_slots=2,
    )


def _sample_hw() -> HardwareInfo:
    return {
        "cpu_cores": 8,
        "ram_gb": 16.0,
        "gpus": [{"index": 0, "name": "Mock GPU", "vram_gb": 8.0}],
    }


def test_register_heartbeat_and_claim_against_mock(tmp_path: Path) -> None:
    client = BackendClient(
        settings=_make_settings(tmp_path, worker_token=None),
        session=_mock_session(),
    )

    worker_id, worker_token = client.register_worker(
        name="box-1",
        hardware=_sample_hw(),
        slots=1,
        labels={"zone": "lab"},
    )
    assert worker_id == str(WORKER_ID)
    assert worker_token == WORKER_TOKEN

    client.worker_heartbeat(slots_free=1, hardware=_sample_hw())
    assert client.claim_trial(slots_free=0, wait=0) is None

    assignment = client.claim_trial(slots_free=1, wait=0)
    assert assignment is not None
    assert assignment["trial_id"] == str(TRIAL_ID)
    assert assignment["attempt"] == CURRENT_ATTEMPT


def test_auth_and_fencing_errors_from_mock(tmp_path: Path) -> None:
    bad_client = BackendClient(
        settings=_make_settings(tmp_path, enrolment_token="wrong", worker_token="wrong"),
        session=_mock_session(),
    )
    with pytest.raises(UnauthorizedError):
        bad_client.register_worker("box", _sample_hw(), slots=1)

    client = BackendClient(settings=_make_settings(tmp_path), session=_mock_session())
    client.worker_id = "99999999-9999-4999-8999-999999999999"
    with pytest.raises(ForbiddenError):
        client.worker_heartbeat(slots_free=1)

    lease = client.trial_heartbeat(str(TRIAL_ID), CURRENT_ATTEMPT)
    assert lease

    with pytest.raises(StaleAttemptError):
        client.trial_heartbeat(str(TRIAL_ID), attempt=1)

    with pytest.raises(LeaseLostError):
        client.trial_heartbeat(str(LEASE_LOST_TRIAL_ID), CURRENT_ATTEMPT)

    with pytest.raises(NotFoundError):
        client.trial_heartbeat("55555555-5555-4555-8555-555555555555", CURRENT_ATTEMPT)

    with pytest.raises(StaleAttemptError):
        client.report_result(
            str(TRIAL_ID),
            attempt=1,
            status="FAILED",
            error="stale",
        )


def test_worker_service_runs_real_script_uploads_artifacts_and_cleans_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JANUS_WORKER_TOKEN", "secret-should-not-leak")
    monkeypatch.setenv("JANUS_ENROLMENT_TOKEN", "secret-enrol-should-not-leak")

    settings = _make_settings(tmp_path, worker_token=None)
    client = BackendClient(settings=settings, session=_mock_session())
    recorded: list[dict[str, Any]] = []
    orig_report = client.report_result

    def spy_report(trial_id: str, **kwargs: Any) -> None:
        recorded.append({"trial_id": trial_id, **kwargs})
        orig_report(trial_id, **kwargs)

    monkeypatch.setattr(client, "report_result", spy_report)

    def executor(
        assignment: Mapping[str, Any],
        workspace: Path,
        hardware: HardwareInfo,
        *,
        cancel_event: threading.Event | None = None,
        dataset_sha256: str = "",
    ) -> TrialExecutionResult:
        script = (
            "import json, os, pathlib\n"
            "assert 'JANUS_WORKER_TOKEN' not in os.environ\n"
            "assert 'JANUS_ENROLMENT_TOKEN' not in os.environ\n"
            "params = json.loads(os.environ['JANUS_TRIAL_PARAMS'])\n"
            "out = pathlib.Path(os.environ['OUTPUT_DIR']) / 'summary.txt'\n"
            "out.write_text(f'lr={params[\"lr\"]}', encoding='utf-8')\n"
            "print('METRIC=0.9125')\n"
        )
        enriched = {**assignment, "code_string": script}
        return execute_trial(
            enriched,
            workspace,
            hardware,
            cancel_event=cancel_event,
            dataset_sha256=dataset_sha256,
        )

    service = WorkerService(
        settings=settings,
        client=client,
        hardware=_sample_hw(),
        worker_name="worker-1",
        executor=executor,
        dataset_fetcher=lambda _ref, _ws: "deadbeef",
        heartbeat_interval_s=60.0,
    )
    service.register()
    claimed = service.run_once(claim_wait_s=0)

    assert claimed is True
    assert len(recorded) == 1
    report = recorded[0]
    assert report["status"] == "SUCCEEDED"
    assert report["metric"] == pytest.approx(0.9125)
    assert report["bundle"]["dataset_sha256"] == "deadbeef"
    assert report["bundle"]["params"] == {"lr": 0.01, "batch_size": 32}
    assert len(report["artifacts"]) == 2  # summary.txt and train.log
    assert all(p.startswith(f"trials/{TRIAL_ID}/{CURRENT_ATTEMPT}/") for p in report["artifacts"])
    assert not (settings.workspace_dir / f"trial_{TRIAL_ID}_attempt_{CURRENT_ATTEMPT}").exists()


def test_stale_attempt_heartbeat_aborts_trial_and_discards_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _make_settings(tmp_path)
    client = BackendClient(settings=settings, session=_mock_session())
    client.worker_id = str(WORKER_ID)

    # Force claim to hand out attempt=1 so mock heartbeat rejects with 409 stale_attempt.
    monkeypatch.setattr(
        client,
        "claim_trial",
        lambda slots_free, wait=0: {
            "trial_id": str(TRIAL_ID),
            "attempt": 1,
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

    def _fake_upload(*_args: Any, **_kwargs: Any) -> str:
        uploads.append("called")
        return ""

    monkeypatch.setattr(client, "upload_artifact", _fake_upload)
    monkeypatch.setattr(
        client,
        "report_result",
        lambda *args, **kwargs: reports.append(kwargs),
    )

    def long_executor(
        assignment: Mapping[str, Any],
        workspace: Path,
        hardware: HardwareInfo,
        *,
        cancel_event: threading.Event | None = None,
        dataset_sha256: str = "",
    ) -> TrialExecutionResult:
        code = "import time\nfor _ in range(100):\n    time.sleep(0.05)\nprint('METRIC=1.0')\n"
        enriched = {**assignment, "code_string": code}
        return execute_trial(
            enriched,
            workspace,
            hardware,
            cancel_event=cancel_event,
            dataset_sha256=dataset_sha256,
        )

    service = WorkerService(
        settings=settings,
        client=client,
        hardware=_sample_hw(),
        executor=long_executor,
        dataset_fetcher=lambda _ref, _ws: "abc",
        heartbeat_interval_s=0.05,
    )
    assert service.run_once(claim_wait_s=0) is True
    assert uploads == []
    assert reports == []
    assert service.get_state()["phase"] == "FENCED"
    assert not (settings.workspace_dir / f"trial_{TRIAL_ID}_attempt_1").exists()


def test_upload_failure_reports_failed_never_succeeded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _make_settings(tmp_path)
    client = BackendClient(settings=settings, session=_mock_session())
    client.worker_id = str(WORKER_ID)

    reports: list[dict[str, Any]] = []
    orig_report = client.report_result

    def spy_report(trial_id: str, **kwargs: Any) -> None:
        reports.append({"trial_id": trial_id, **kwargs})
        orig_report(trial_id, **kwargs)

    monkeypatch.setattr(client, "report_result", spy_report)
    monkeypatch.setattr(
        client,
        "upload_artifact",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(UploadError("storage 500")),
    )

    def executor(
        assignment: Mapping[str, Any],
        workspace: Path,
        hardware: HardwareInfo,
        *,
        cancel_event: threading.Event | None = None,
        dataset_sha256: str = "",
    ) -> TrialExecutionResult:
        return execute_trial(
            {**assignment, "code_string": "print('METRIC=0.5')\n"},
            workspace,
            hardware,
            cancel_event=cancel_event,
            dataset_sha256=dataset_sha256,
        )

    service = WorkerService(
        settings=settings,
        client=client,
        hardware=_sample_hw(),
        executor=executor,
        dataset_fetcher=lambda _ref, _ws: "abc",
        heartbeat_interval_s=60.0,
    )
    service.run_once(claim_wait_s=0)

    assert len(reports) == 1
    assert reports[0]["status"] == "FAILED"
    assert "Artifact upload failed" in reports[0]["error"]
    assert reports[0]["artifacts"] == []


def test_live_uvicorn_mock_smoke(tmp_path: Path) -> None:
    """End-to-end smoke test over real TCP HTTP against Backend.mock."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    config = uvicorn.Config(mock_app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    deadline = time.monotonic() + 5.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "Backend.mock uvicorn server failed to start"

    try:
        settings = _make_settings(
            tmp_path,
            api_url=f"http://127.0.0.1:{port}",
            worker_token=None,
        )

        def executor(
            assignment: Mapping[str, Any],
            workspace: Path,
            hardware: HardwareInfo,
            *,
            cancel_event: threading.Event | None = None,
            dataset_sha256: str = "",
        ) -> TrialExecutionResult:
            code = (
                "import json, os\n"
                "p = json.loads(os.environ['JANUS_TRIAL_PARAMS'])\n"
                "print(f'METRIC={p[\"lr\"] * 10}')\n"
            )
            return execute_trial(
                {**assignment, "code_string": code},
                workspace,
                hardware,
                cancel_event=cancel_event,
                dataset_sha256=dataset_sha256,
            )

        service = WorkerService(
            settings=settings,
            hardware=_sample_hw(),
            worker_name="live-smoke-worker",
            executor=executor,
            dataset_fetcher=lambda _ref, _ws: "live-smoke-sha",
            heartbeat_interval_s=60.0,
        )
        worker_id, worker_token = service.register()
        assert worker_id == str(WORKER_ID)
        assert worker_token == WORKER_TOKEN

        assert service.run_once(claim_wait_s=0) is True
        state = service.get_state()
        assert state["phase"] == "SUCCEEDED"
        assert state["last_metric"] == pytest.approx(0.1)
    finally:
        server.should_exit = True
        server_thread.join(timeout=5.0)
        assert not (settings.workspace_dir / f"trial_{TRIAL_ID}_attempt_{CURRENT_ATTEMPT}").exists()


def test_prepare_dataset_zip_slip_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bad_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../../escape.txt", "nope")

    class _FakeResp:
        def raise_for_status(self) -> None:
            pass

        def iter_content(self, chunk_size: int = 65536) -> Iterator[bytes]:
            del chunk_size
            yield bad_zip.read_bytes()

    session = requests.Session()
    monkeypatch.setattr(session, "get", lambda *a, **kw: _FakeResp())

    with pytest.raises(ValueError, match="Unsafe zip entry path"):
        prepare_dataset(
            {"kind": "url", "url": "https://example.com/evil.zip"},
            tmp_path / "ws",
            session=session,
        )
