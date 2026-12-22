"""Unit tests for Person A review notes across Engine and Backend/search."""

from __future__ import annotations

import logging
import os
import socket
import stat
from pathlib import Path
from typing import Any

import pytest
import requests

from Backend.search.validation import validate_search_space
from Engine.backend_client import BackendClient, UploadError
from Engine.config import WorkerSettings
from Engine.dataset_handler import prepare_dataset
from Engine.worker_service import WorkerService


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/data.csv",
        "http://localhost:8000/data.csv",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal.zip",
        "http://100.64.0.1/data.csv",
        "http://192.168.1.10/data.csv",
        "http://[::1]/data.csv",
    ],
)
def test_dataset_handler_rejects_private_loopback_and_link_local_urls(
    tmp_path: Path,
    bad_url: str,
) -> None:
    with pytest.raises(ValueError, match="Disallowed dataset"):
        prepare_dataset({"kind": "url", "url": bad_url}, tmp_path / "ws")


def test_dataset_handler_rejects_dns_resolving_to_private_ip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))],
    )
    with pytest.raises(ValueError, match="resolving to"):
        prepare_dataset(
            {"kind": "url", "url": "https://evil.example.org/data.csv"},
            tmp_path / "ws",
        )


def test_dataset_handler_checks_each_redirect_hop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, *_a, **_kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )

    class _FakeResp:
        def __init__(self, status_code: int, headers: dict[str, str]) -> None:
            self.status_code = status_code
            self.headers = headers

        def close(self) -> None:
            pass

    class _RedirectSession(requests.Session):
        def get(self, url: str, **_kwargs: Any) -> Any:  # type: ignore[override]
            return _FakeResp(302, {"Location": "http://169.254.169.254/latest/meta-data/"})

    with pytest.raises(ValueError, match="Disallowed dataset"):
        prepare_dataset(
            {"kind": "url", "url": "https://public.example.org/data.csv"},
            tmp_path / "ws",
            session=_RedirectSession(),
        )


def test_search_validation_bounds_magnitudes_and_catches_overflow() -> None:
    with pytest.raises(ValueError, match="overflows float range"):
        validate_search_space({"lr": {"type": "float", "low": 0, "high": 10**400}})
    with pytest.raises(ValueError, match="magnitude exceeds"):
        validate_search_space({"lr": {"type": "float", "low": 0.0, "high": 1e150}})
    with pytest.raises(ValueError, match="magnitude exceeds"):
        validate_search_space({"n": {"type": "int", "low": 0, "high": 10**25}})


def test_upload_artifact_uses_lstat_and_detects_ino_dev_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = tmp_path / "artifact.txt"
    f.write_text("hello", encoding="utf-8")

    settings = WorkerSettings(
        api_url="http://mock.local",
        enrolment_token=None,
        worker_token="tok",
        workspace_dir=tmp_path,
        max_slots=1,
    )
    client = BackendClient(settings=settings)

    def fake_lstat(_path: Path) -> os.stat_result:
        return os.stat_result((stat.S_IFREG | 0o644, 111, 222, 1, 0, 0, 5, 0, 0, 0))

    def fake_fstat(_fd: int) -> os.stat_result:
        return os.stat_result((stat.S_IFREG | 0o644, 999, 222, 1, 0, 0, 5, 0, 0, 0))

    monkeypatch.setattr(os, "lstat", fake_lstat)
    monkeypatch.setattr(os, "fstat", fake_fstat)

    with pytest.raises(UploadError, match="changed or linked"):
        client.upload_artifact("trial-1", 1, f)


def test_worker_service_throttles_docker_unavailable_error_logs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = WorkerSettings(
        api_url="http://mock.local",
        enrolment_token=None,
        worker_token="tok",
        workspace_dir=tmp_path / "ws",
        max_slots=1,
    )
    client = BackendClient(settings=settings)
    client.worker_id = "w-1"
    service = WorkerService(
        settings=settings,
        client=client,
        hardware={"cpu_cores": 2, "ram_gb": 4.0, "gpus": []},
    )

    monkeypatch.setattr("Engine.worker_service.is_docker_available", lambda: False)
    with caplog.at_level(logging.ERROR, logger="janus.worker.service"):
        assert service.run_once() is False
        assert service.run_once() is False
        assert service.run_once() is False

    error_records = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(error_records) == 1
