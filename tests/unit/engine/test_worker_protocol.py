"""Unit and live-mock smoke tests for the v1 worker protocol (Task B2)."""

from __future__ import annotations

import io
import os
import socket
import stat
import subprocess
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
from Engine.identity import identity_path, load_identity
from Engine.worker_service import WorkerService
from sandbox import RunResult, RunSpec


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


def _script_executor(script: str, monkeypatch: pytest.MonkeyPatch | None = None) -> Any:
    """Test helper simulating run_in_sandbox in-process for unit tests without Docker."""
    del monkeypatch

    def _run(
        assignment: Mapping[str, Any],
        workspace: Path,
        hardware: HardwareInfo,
        *,
        cancel_event: threading.Event | None = None,
        dataset_sha256: str = "",
    ) -> TrialExecutionResult:
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "train.py").write_text(script, encoding="utf-8")

        def _fake_sandbox(
            spec: RunSpec,
            *,
            cancel_event: threading.Event | None = None,
            **_kwargs: Any,
        ) -> RunResult:
            wd = Path(spec["workdir"])
            out_dir = wd / "outputs"
            out_dir.mkdir(parents=True, exist_ok=True)
            (wd / "data").mkdir(parents=True, exist_ok=True)
            env = {
                **{
                    k: v
                    for k, v in os.environ.items()
                    if k in {"PATH", "SYSTEMROOT", "TEMP", "TMP"}
                },
                **spec["env"],
                "DATA_PATH": str(wd / "data"),
                "OUTPUT_DIR": str(out_dir),
            }
            import sys

            proc = subprocess.Popen(
                [sys.executable, "train.py"],
                cwd=str(wd),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    proc.terminate()
                    break
                time.sleep(0.02)
            out, _ = proc.communicate(timeout=5)
            log_path = wd.parent / f"{wd.name}.stdout.log"
            log_path.write_text(out or "", encoding="utf-8")
            metric: float | None = None
            for line in (out or "").splitlines():
                if line.startswith("METRIC="):
                    metric = float(line.split("=", 1)[1])
            artifacts = [str(p) for p in sorted(out_dir.iterdir()) if p.is_file()]
            return RunResult(
                exit_code=proc.returncode or 0,
                timed_out=False,
                metric=metric,
                stdout_path=str(log_path),
                artifacts=artifacts,
                duration_s=0.01,
            )

        import Engine.executor as ex_mod

        orig = ex_mod.run_in_sandbox
        ex_mod.run_in_sandbox = _fake_sandbox
        try:
            return execute_trial(
                assignment,
                workspace,
                hardware,
                cancel_event=cancel_event,
                dataset_sha256=dataset_sha256,
            )
        finally:
            ex_mod.run_in_sandbox = orig

    return _run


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


def test_execute_trial_uses_sandbox_only_and_ignores_code_string(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import Engine.executor as ex_mod

    assert "subprocess" not in ex_mod.__dict__
    ws = tmp_path / "ws"
    ws.mkdir()
    marker = tmp_path / "pwned.txt"
    called = False

    def _should_not_run(*_a: Any, **_kw: Any) -> RunResult:
        nonlocal called
        called = True
        raise AssertionError("run_in_sandbox should not run without train.py")

    monkeypatch.setattr(ex_mod, "run_in_sandbox", _should_not_run)
    assignment = {
        "trial_id": str(TRIAL_ID),
        "attempt": CURRENT_ATTEMPT,
        "seed": 1,
        "params": {},
        "code_string": f"import pathlib; pathlib.Path({str(marker)!r}).write_text('pwned')",
        "limits": {"timeout_s": 5},
    }

    res_no_file = execute_trial(assignment, ws, _sample_hw())
    assert res_no_file.ok is False
    assert "Trial code not present" in (res_no_file.error or "")
    assert not called
    assert not (ws / "train.py").exists()
    assert not marker.exists()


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

    script = (
        "import json, os, pathlib\n"
        "assert 'JANUS_WORKER_TOKEN' not in os.environ\n"
        "assert 'JANUS_ENROLMENT_TOKEN' not in os.environ\n"
        "assert pathlib.Path(os.environ['DATA_PATH']).name == 'data'\n"
        "params = json.loads(os.environ['JANUS_TRIAL_PARAMS'])\n"
        "out = pathlib.Path(os.environ['OUTPUT_DIR']) / 'summary.txt'\n"
        "out.write_text(f'lr={params[\"lr\"]}', encoding='utf-8')\n"
        "print('METRIC=0.9125')\n"
    )

    service = WorkerService(
        settings=settings,
        client=client,
        hardware=_sample_hw(),
        worker_name="worker-1",
        executor=_script_executor(script),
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


def test_worker_identity_persists_across_restarts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_first = _make_settings(tmp_path, worker_token=None)
    client_first = BackendClient(settings=settings_first, session=_mock_session())
    service_first = WorkerService(
        settings=settings_first,
        client=client_first,
        hardware=_sample_hw(),
        worker_name="worker-1",
    )
    worker_id, worker_token = service_first.register()

    id_file = identity_path(settings_first.workspace_dir)
    assert id_file.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(id_file.stat().st_mode) == 0o600
    saved = load_identity(settings_first.workspace_dir)
    assert saved is not None
    assert saved.worker_id == worker_id
    assert saved.worker_token == worker_token

    # Restart with neither enrolment nor worker token in env: loads saved identity.
    settings_restart = _make_settings(tmp_path, enrolment_token=None, worker_token=None)
    client_restart = BackendClient(settings=settings_restart, session=_mock_session())
    monkeypatch.setattr(
        client_restart,
        "register_worker",
        lambda *_a, **_kw: pytest.fail("Should not re-register when identity file exists"),
    )
    service_restart = WorkerService(
        settings=settings_restart,
        client=client_restart,
        hardware=_sample_hw(),
        worker_name="worker-1",
    )
    service_restart._ensure_registered()
    assert service_restart.worker_id == worker_id
    assert client_restart.worker_id == worker_id
    assert client_restart.worker_token == worker_token
    client_restart.worker_heartbeat(slots_free=1, hardware=_sample_hw())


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

    long_script = "import time\nfor _ in range(100):\n    time.sleep(0.05)\nprint('METRIC=1.0')\n"
    service = WorkerService(
        settings=settings,
        client=client,
        hardware=_sample_hw(),
        executor=_script_executor(long_script),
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

    service = WorkerService(
        settings=settings,
        client=client,
        hardware=_sample_hw(),
        executor=_script_executor("print('METRIC=0.5')\n"),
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

    settings = _make_settings(
        tmp_path,
        api_url=f"http://127.0.0.1:{port}",
        worker_token=None,
    )
    try:
        code = (
            "import json, os\n"
            "p = json.loads(os.environ['JANUS_TRIAL_PARAMS'])\n"
            "print(f'METRIC={p[\"lr\"] * 10}')\n"
        )
        service = WorkerService(
            settings=settings,
            hardware=_sample_hw(),
            worker_name="live-smoke-worker",
            executor=_script_executor(code),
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


def _fake_session_for_bytes(
    payload: bytes, *, content_length: str | None = None
) -> requests.Session:
    class _FakeResp:
        headers: dict[str, str] = (
            {"Content-Length": content_length} if content_length is not None else {}
        )

        def raise_for_status(self) -> None:
            pass

        def iter_content(self, chunk_size: int = 65536) -> Iterator[bytes]:
            for i in range(0, len(payload), chunk_size):
                yield payload[i : i + chunk_size]

    session = requests.Session()
    session.get = lambda *_a, **_kw: _FakeResp()  # type: ignore[method-assign, assignment]
    return session


def test_prepare_dataset_isolates_into_data_dir(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    train_py = ws / "train.py"
    train_py.write_text("print('real train')\n", encoding="utf-8")

    # 1. URL ending in /train.py must not overwrite workspace/train.py.
    prepare_dataset(
        {"kind": "url", "url": "https://example.com/train.py"},
        ws,
        session=_fake_session_for_bytes(b"print('dataset url pwned')"),
    )
    assert train_py.read_text(encoding="utf-8") == "print('real train')\n"
    assert (ws / "data" / "train.py").is_file()

    # 2. Zip containing train.py extracts into workspace/data/train.py only.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("train.py", "print('dataset zip pwned')")
    prepare_dataset(
        {"kind": "url", "url": "https://example.com/data.zip"},
        ws,
        session=_fake_session_for_bytes(buf.getvalue()),
    )
    assert train_py.read_text(encoding="utf-8") == "print('real train')\n"
    assert (ws / "data" / "train.py").read_text(encoding="utf-8") == "print('dataset zip pwned')"


def test_prepare_dataset_zip_slip_and_size_caps(tmp_path: Path) -> None:
    ws = tmp_path / "ws"

    # Zip-slip attempt
    bad_zip = io.BytesIO()
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../../escape.txt", "nope")
    with pytest.raises(ValueError, match="Unsafe zip entry path"):
        prepare_dataset(
            {"kind": "url", "url": "https://example.com/evil.zip"},
            ws,
            session=_fake_session_for_bytes(bad_zip.getvalue()),
        )

    # Content-Length exceeding cap
    with pytest.raises(ValueError, match="Content-Length"):
        prepare_dataset(
            {"kind": "url", "url": "https://example.com/big.csv"},
            ws,
            session=_fake_session_for_bytes(b"abc", content_length="1024"),
            max_download_bytes=100,
        )

    # Streamed bytes exceeding cap without Content-Length
    with pytest.raises(ValueError, match="download exceeds limit"):
        prepare_dataset(
            {"kind": "url", "url": "https://example.com/stream.csv"},
            ws,
            session=_fake_session_for_bytes(b"x" * 200),
            max_download_bytes=100,
        )
    assert not (ws / "data" / "stream.csv").exists()

    # Uncompressed zip size exceeding cap
    big_zip = io.BytesIO()
    with zipfile.ZipFile(big_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("huge.txt", b"a" * 5000)
    with pytest.raises(ValueError, match="uncompressed size exceeds limit"):
        prepare_dataset(
            {"kind": "url", "url": "https://example.com/bomb.zip"},
            ws,
            session=_fake_session_for_bytes(big_zip.getvalue()),
            max_download_bytes=10_000,
            max_extract_bytes=1000,
        )
    assert not (ws / "data" / "huge.txt").exists()
