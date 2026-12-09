"""Unit tests for Engine/config.py and B1 cleanup guarantees."""

from __future__ import annotations

from pathlib import Path

import pytest

from Engine.config import WorkerSettings, load_settings


def test_load_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "JANUS_API_URL",
        "JANUS_ENROLMENT_TOKEN",
        "JANUS_WORKER_TOKEN",
        "JANUS_WORKSPACE_DIR",
        "JANUS_MAX_SLOTS",
    ):
        monkeypatch.delenv(var, raising=False)

    settings = load_settings()

    assert isinstance(settings, WorkerSettings)
    assert settings.api_url == "http://localhost:8000"
    assert settings.enrolment_token is None
    assert settings.worker_token is None
    assert settings.workspace_dir == Path("./workspace")
    assert settings.max_slots == 1


def test_load_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JANUS_API_URL", "https://api.example.com/")
    monkeypatch.setenv("JANUS_ENROLMENT_TOKEN", "enrol-secret")
    monkeypatch.setenv("JANUS_WORKER_TOKEN", "worker-secret")
    monkeypatch.setenv("JANUS_WORKSPACE_DIR", "/tmp/janus-work")
    monkeypatch.setenv("JANUS_MAX_SLOTS", "4")

    settings = load_settings()

    assert settings.api_url == "https://api.example.com"
    assert settings.enrolment_token == "enrol-secret"
    assert settings.worker_token == "worker-secret"
    assert settings.workspace_dir == Path("/tmp/janus-work")
    assert settings.max_slots == 4


def test_repr_redacts_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JANUS_ENROLMENT_TOKEN", "super-secret-enrol")
    monkeypatch.setenv("JANUS_WORKER_TOKEN", "super-secret-worker")

    rendered = repr(load_settings())

    assert "super-secret-enrol" not in rendered
    assert "super-secret-worker" not in rendered
    assert "***" in rendered


@pytest.mark.parametrize("bad_slots", ["0", "-2", "abc"])
def test_invalid_max_slots_raises(
    monkeypatch: pytest.MonkeyPatch, bad_slots: str
) -> None:
    monkeypatch.setenv("JANUS_MAX_SLOTS", bad_slots)

    with pytest.raises(ValueError, match="JANUS_MAX_SLOTS"):
        load_settings()


def test_empty_api_url_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JANUS_API_URL", "   ")

    with pytest.raises(ValueError, match="JANUS_API_URL"):
        load_settings()
