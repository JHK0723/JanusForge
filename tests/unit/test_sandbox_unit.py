"""Unit tests for sandbox/ command building and security controls (Task B8)."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from sandbox import RunSpec, build_docker_command, run_in_sandbox, validate_image


def _make_spec(tmp_path: Path, **overrides: Any) -> RunSpec:
    spec: RunSpec = {
        "image": "python:3.12-slim",
        "workdir": str(tmp_path),
        "command": ["python", "train.py"],
        "env": {"JANUS_TRIAL_PARAMS": '{"lr": 0.01}'},
        "limits": {"cpus": 1.5, "memory_gb": 1.0, "pids": 64, "timeout_s": 30},
        "gpu_index": None,
    }
    spec.update(overrides)  # type: ignore[typeddict-item]
    return spec


def test_build_docker_command_applies_hardening_flags(tmp_path: Path) -> None:
    cmd = build_docker_command(_make_spec(tmp_path, gpu_index=1), "janus-test-1")

    assert cmd[:4] == ["docker", "run", "--rm", "--init"]
    assert "--network" in cmd and cmd[cmd.index("--network") + 1] == "none"
    assert "--cap-drop" in cmd and cmd[cmd.index("--cap-drop") + 1] == "ALL"
    assert (
        "--security-opt" in cmd and cmd[cmd.index("--security-opt") + 1] == "no-new-privileges:true"
    )
    assert "--read-only" in cmd
    assert "--user" in cmd and ":" in cmd[cmd.index("--user") + 1]
    assert cmd[cmd.index("--user") + 1] != "0:0"
    assert "--cpus" in cmd and cmd[cmd.index("--cpus") + 1] == "1.5"
    assert "--memory" in cmd and cmd[cmd.index("--memory") + 1] == "1024m"
    assert "--memory-swap" in cmd and cmd[cmd.index("--memory-swap") + 1] == "1024m"
    assert "--pids-limit" in cmd and cmd[cmd.index("--pids-limit") + 1] == "64"
    assert "--gpus" in cmd and cmd[cmd.index("--gpus") + 1] == "device=1"
    assert f"{tmp_path.resolve()}:/workspace:rw" in cmd
    assert "-e" in cmd and 'JANUS_TRIAL_PARAMS={"lr": 0.01}' in cmd
    assert cmd[-3:] == ["python:3.12-slim", "python", "train.py"]


def test_build_docker_command_omits_gpus_when_none(tmp_path: Path) -> None:
    cmd = build_docker_command(_make_spec(tmp_path, gpu_index=None), "janus-test-2")
    assert "--gpus" not in cmd


def test_validate_image_rejects_untrusted_images() -> None:
    assert validate_image("janusforge/python-cpu:3.12") == "janusforge/python-cpu:3.12"
    with pytest.raises(ValueError, match="curated sandbox allow-list"):
        validate_image("evil/untrusted:latest")
    with pytest.raises(ValueError, match="curated sandbox allow-list"):
        validate_image("")


def test_build_docker_command_validates_inputs(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="workdir does not exist"):
        build_docker_command(_make_spec(tmp_path, workdir=str(tmp_path / "missing")), "c1")

    with pytest.raises(ValueError, match="command must not be empty"):
        build_docker_command(_make_spec(tmp_path, command=[]), "c2")

    with pytest.raises(ValueError, match="must be positive"):
        build_docker_command(
            _make_spec(
                tmp_path,
                limits={"cpus": 0, "memory_gb": 1, "pids": 10, "timeout_s": 10},
            ),
            "c3",
        )

    with pytest.raises(ValueError, match="Invalid env var name"):
        build_docker_command(_make_spec(tmp_path, env={"BAD=KEY": "1"}), "c4")


def test_run_in_sandbox_does_not_leak_host_env_and_cancels_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JANUS_WORKER_TOKEN", "super-secret-worker-token")
    captured: dict[str, Any] = {}
    removed: list[str] = []

    class _FakeProcess:
        returncode = 137

        def poll(self) -> int | None:
            return None

        def terminate(self) -> None:
            pass

        def kill(self) -> None:
            pass

        def communicate(self, timeout: float | None = None) -> tuple[str, str]:
            del timeout
            return ("cancelled\n", "")

    def fake_popen(cmd: list[str], **kwargs: Any) -> _FakeProcess:
        captured["cmd"] = cmd
        captured["env"] = kwargs.get("env")
        return _FakeProcess()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr("sandbox.runner._force_remove_container", removed.append)

    cancel = threading.Event()
    cancel.set()
    result = run_in_sandbox(_make_spec(tmp_path), cancel_event=cancel)

    assert "JANUS_WORKER_TOKEN" not in captured["env"]
    assert len(removed) == 1
    assert result["timed_out"] is False
    assert result["exit_code"] == 137
