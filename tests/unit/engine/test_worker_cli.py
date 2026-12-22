"""Unit tests for Task B21 worker CLI and packaging entrypoint."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from Engine.main import build_parser, main, settings_from_args
from Engine.worker_service import WorkerService


def test_pyproject_exposes_janus_worker_entrypoint() -> None:
    pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    scripts = pyproject["project"]["scripts"]
    assert scripts["janus-worker"] == "Engine.main:main"


def test_settings_from_args_overrides_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JANUS_API_URL", "http://env.local:8000")
    monkeypatch.setenv("JANUS_ENROLMENT_TOKEN", "env-enrol")
    args = build_parser().parse_args(
        [
            "--api-url",
            "https://api.janus.local/",
            "--enrolment-token",
            "cli-enrol",
            "--workspace-dir",
            str(tmp_path),
            "--max-slots",
            "3",
        ]
    )
    settings = settings_from_args(args)
    assert settings.api_url == "https://api.janus.local"
    assert settings.enrolment_token == "cli-enrol"
    assert settings.workspace_dir == tmp_path
    assert settings.max_slots == 3


def test_main_register_only_registers_with_enrolment_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: dict[str, object] = {}

    def fake_register(self: WorkerService) -> tuple[str, str]:
        seen["api_url"] = self.settings.api_url
        seen["enrolment_token"] = self.settings.enrolment_token
        seen["worker_name"] = self.worker_name
        return ("worker-uuid-123", "secret-worker-token")

    monkeypatch.setattr(WorkerService, "register", fake_register)

    exit_code = main(
        [
            "--api-url",
            "https://api.janus.local",
            "--enrolment-token",
            "enrol-secret",
            "--workspace-dir",
            str(tmp_path),
            "--name",
            "gpu-box-1",
            "--register-only",
        ]
    )
    assert exit_code == 0
    assert seen == {
        "api_url": "https://api.janus.local",
        "enrolment_token": "enrol-secret",
        "worker_name": "gpu-box-1",
    }
    out = capsys.readouterr().out.strip()
    assert out == "worker-uuid-123"
    assert "secret-worker-token" not in out
