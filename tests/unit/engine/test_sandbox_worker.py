"""Unit tests for wiring sandbox/ into Engine/ (Task B9)."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

import pytest

from Backend.mock.worker_api import WORKER_ID, WORKER_TOKEN
from Engine.backend_client import BackendClient, UploadError
from Engine.config import WorkerSettings
from Engine.executor import execute_trial
from Engine.hardware import HardwareInfo
from Engine.worker_service import WorkerService
from sandbox import RunResult, RunSpec
from tests.unit.engine.test_worker_protocol import _mock_session


def _settings(tmp_path: Path) -> WorkerSettings:
    return WorkerSettings(
        api_url="http://mock.local",
        enrolment_token=None,
        worker_token=WORKER_TOKEN,
        workspace_dir=tmp_path / "workspace",
        max_slots=2,
    )


def _gpu_hw() -> HardwareInfo:
    return {
        "cpu_cores": 8,
        "ram_gb": 16.0,
        "gpus": [{"index": 2, "name": "RTX 4090", "vram_gb": 24.0}],
    }


def test_execute_trial_builds_sandbox_runspec_and_cleans_log(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = tmp_path / "workspace" / "trial_t1_attempt_1"
    ws.mkdir(parents=True)
    (ws / "train.py").write_text("print('METRIC=1.0')\n", encoding="utf-8")
    stdout_log = ws.parent / "janus-test.stdout.log"
    stdout_log.write_text("METRIC=0.88\n", encoding="utf-8")

    captured: dict[str, Any] = {}

    def fake_sandbox(spec: RunSpec, *, cancel_event: threading.Event | None = None) -> RunResult:
        captured["spec"] = spec
        captured["cancel_event"] = cancel_event
        return RunResult(
            exit_code=0,
            timed_out=False,
            metric=0.88,
            stdout_path=str(stdout_log),
            artifacts=[],
            duration_s=1.25,
        )

    monkeypatch.setattr("Engine.executor.run_in_sandbox", fake_sandbox)
    assignment = {
        "trial_id": "t1",
        "attempt": 1,
        "seed": 7,
        "params": {"lr": 0.01},
        "image": "janusforge/python-gpu:3.12",
        "requirements": {"requires_gpu": True, "min_vram_gb": 8, "min_ram_gb": 4},
        "limits": {"cpus": 2, "memory_gb": 4, "timeout_s": 120},
    }

    res = execute_trial(assignment, ws, _gpu_hw(), dataset_sha256="ds123")

    assert res.ok is True
    assert res.metric == pytest.approx(0.88)
    assert res.gpu_seconds == pytest.approx(1.25)
    assert res.stdout_path == stdout_log
    assert stdout_log in res.artifacts

    spec = captured["spec"]
    assert spec["image"] == "janusforge/python-gpu:3.12"
    assert spec["workdir"] == str(ws.resolve())
    assert spec["gpu_index"] == 2
    assert spec["env"]["DATA_PATH"] == "/workspace/data"
    assert spec["env"]["OUTPUT_DIR"] == "/workspace/outputs"
    assert spec["env"]["JANUS_SEED"] == "7"


def test_worker_skips_claiming_when_docker_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = BackendClient(settings=_settings(tmp_path), session=_mock_session())
    client.worker_id = str(WORKER_ID)
    claimed = False

    def fail_claim(*_a: Any, **_kw: Any) -> None:
        nonlocal claimed
        claimed = True

    monkeypatch.setattr(client, "claim_trial", fail_claim)
    monkeypatch.setattr("Engine.worker_service.is_docker_available", lambda: False)

    service = WorkerService(settings=_settings(tmp_path), client=client, hardware=_gpu_hw())
    assert service.run_once(claim_wait_s=0) is False
    assert claimed is False
    assert service.get_state()["phase"] == "ERROR"


def test_upload_artifact_rejects_hardlinks_and_symlinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = BackendClient(settings=_settings(tmp_path), session=_mock_session())
    real_file = tmp_path / "real.txt"
    real_file.write_text("data", encoding="utf-8")
    hardlink = tmp_path / "hard.txt"
    os.link(real_file, hardlink)

    with pytest.raises(UploadError, match="non-regular or hardlinked"):
        client.upload_artifact("22222222-2222-4222-8222-222222222222", 2, hardlink)

    hardlink.unlink()

    link = tmp_path / "link.txt"
    try:
        link.symlink_to(real_file)
    except OSError:
        link = real_file
    if link is not real_file:
        with pytest.raises(UploadError, match="non-regular or hardlinked"):
            client.upload_artifact("22222222-2222-4222-8222-222222222222", 2, link)

    if hasattr(os, "O_NOFOLLOW"):
        monkeypatch.setattr(
            os,
            "open",
            lambda *_a, **_kw: (_ for _ in ()).throw(OSError("ELOOP")),
        )
        with pytest.raises(UploadError, match="Cannot open artifact"):
            client.upload_artifact("22222222-2222-4222-8222-222222222222", 2, real_file)
