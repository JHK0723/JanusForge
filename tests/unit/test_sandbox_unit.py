"""Unit tests for sandbox/ command building and security controls (Task B8)."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from sandbox import RunSpec, build_docker_command, run_in_sandbox, validate_image
from sandbox.runner import _collect_artifacts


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

    assert "docker" in Path(cmd[0]).name.lower()
    assert cmd[1:4] == ["run", "--rm", "--init"]
    assert "--network" in cmd and cmd[cmd.index("--network") + 1] == "none"
    assert "--cap-drop" in cmd and cmd[cmd.index("--cap-drop") + 1] == "ALL"
    assert (
        "--security-opt" in cmd and cmd[cmd.index("--security-opt") + 1] == "no-new-privileges:true"
    )
    assert "--read-only" in cmd
    assert "--tmpfs" in cmd and "/tmp:rw,noexec,nosuid,size=256m" in cmd
    assert "--user" in cmd and ":" in cmd[cmd.index("--user") + 1]
    assert cmd[cmd.index("--user") + 1] != "0:0"
    assert "--cpus" in cmd and cmd[cmd.index("--cpus") + 1] == "1.5"
    assert "--memory" in cmd and cmd[cmd.index("--memory") + 1] == "1024m"
    assert "--memory-swap" in cmd and cmd[cmd.index("--memory-swap") + 1] == "1024m"
    assert "--pids-limit" in cmd and cmd[cmd.index("--pids-limit") + 1] == "64"
    assert "--gpus" in cmd and cmd[cmd.index("--gpus") + 1] == "device=1"
    assert "--mount" in cmd and f"type=bind,src={tmp_path.resolve()},dst=/workspace" in cmd
    assert "-e" in cmd and 'JANUS_TRIAL_PARAMS={"lr": 0.01}' in cmd
    assert "HOME=/workspace" in cmd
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
        stdout = None

        def poll(self) -> int | None:
            return None

        def terminate(self) -> None:
            pass

        def kill(self) -> None:
            pass

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 137

    def fake_popen(cmd: list[str], **kwargs: Any) -> _FakeProcess:
        captured["cmd"] = cmd
        captured["env"] = kwargs.get("env")
        return _FakeProcess()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr("sandbox.runner._force_remove_container", removed.append)

    workdir = tmp_path / "trial"
    workdir.mkdir()
    cancel = threading.Event()
    cancel.set()
    result = run_in_sandbox(_make_spec(workdir), cancel_event=cancel)

    assert "JANUS_WORKER_TOKEN" not in captured["env"]
    assert len(removed) == 1
    assert result["timed_out"] is False
    assert result["exit_code"] == 137
    assert Path(result["stdout_path"]).parent != workdir


def test_run_in_sandbox_drains_chatty_output_and_truncates_log(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workdir = tmp_path / "trial"
    workdir.mkdir()
    chatty_code = "for i in range(4000):\n    print('step', i, 'x' * 120)\nprint('METRIC=0.42')\n"
    monkeypatch.setattr(
        "sandbox.runner.build_docker_command",
        lambda *_a, **_kw: [sys.executable, "-c", chatty_code],
    )

    result = run_in_sandbox(
        _make_spec(workdir, limits={"cpus": 1.0, "memory_gb": 0.5, "pids": 16, "timeout_s": 5}),
        max_stdout_bytes=4096,
    )

    assert result["timed_out"] is False
    assert result["exit_code"] == 0
    assert result["metric"] == pytest.approx(0.42)
    log_text = Path(result["stdout_path"]).read_text(encoding="utf-8")
    assert "[log truncated after max size]" in log_text


def test_run_in_sandbox_caps_output_without_newlines(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One 50 MB line must not be buffered whole: the log stays capped, the metric is read."""
    workdir = tmp_path / "trial"
    workdir.mkdir()
    code = (
        "import sys\n"
        "for _ in range(50):\n"
        "    sys.stdout.write('x' * 1_000_000)\n"
        "sys.stdout.write('METRIC=0.5')\n"
    )
    monkeypatch.setattr(
        "sandbox.runner.build_docker_command",
        lambda *_a, **_kw: [sys.executable, "-c", code],
    )

    result = run_in_sandbox(
        _make_spec(workdir, limits={"cpus": 1.0, "memory_gb": 0.5, "pids": 16, "timeout_s": 30}),
        max_stdout_bytes=4096,
    )

    assert result["timed_out"] is False
    assert result["metric"] == pytest.approx(0.5)
    log = Path(result["stdout_path"]).read_bytes()
    assert len(log) <= 4096 + 64
    assert log.endswith(b"[log truncated after max size]\n")


def test_collect_artifacts_skips_symlinks_and_hardlinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    good = outputs / "good.txt"
    good.write_text("ok", encoding="utf-8")
    linked = outputs / "hardlink.txt"
    os.link(good, linked)

    # Hardlinked files have st_nlink > 1, so both are skipped for safety;
    # test with a separate single-link file plus symlinked stat simulation.
    single = outputs / "single.txt"
    single.write_text("solo", encoding="utf-8")

    symlink_like = outputs / "sym.txt"
    symlink_like.write_text("target", encoding="utf-8")

    orig_lstat = Path.lstat

    def fake_lstat(self: Path) -> os.stat_result:
        st = orig_lstat(self)
        if self.name == "sym.txt":
            # Simulate a symlink mode bit in st_mode.
            values = list(st)
            values[0] = (int(values[0]) & ~0o170000) | stat.S_IFLNK
            return os.stat_result(values)
        return st

    monkeypatch.setattr(Path, "lstat", fake_lstat)
    collected = _collect_artifacts(outputs)

    assert collected == [str(single)]
