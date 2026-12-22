"""Unit tests for Task B10 reproducibility bundle capture."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from Backend.api.worker_schemas import Bundle
from Engine.executor import execute_trial
from Engine.hardware import HardwareInfo
from sandbox import runner as sandbox_runner


def _completed(
    stdout: str = "",
    stderr: str = "",
    returncode: int = 0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["docker"],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


def test_inspect_image_digest_prefers_repo_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert cmd[:3] == [sandbox_runner._docker_executable(), "image", "inspect"]
        return _completed(
            stdout=(
                '["python@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"]'
                "|sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\n"
            )
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    digest = sandbox_runner.inspect_image_digest("python:3.12-slim")
    assert (
        digest == "python@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    )


def test_inspect_image_digest_falls_back_to_image_id_then_tag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_kw: _completed(
            stdout="[]|sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc\n"
        ),
    )
    assert (
        sandbox_runner.inspect_image_digest("python:3.12-slim")
        == "sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
    )

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_kw: _completed(returncode=1),
    )
    assert sandbox_runner.inspect_image_digest("python:3.12-slim") == "unknown"


def test_inspect_runtime_metadata_parses_and_caches_by_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sandbox_runner._RUNTIME_META_CACHE.clear()
    calls = 0

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        assert "--network" in cmd
        assert "none" in cmd
        assert "--read-only" in cmd
        return _completed(
            stdout=json.dumps(
                {
                    "python_version": "3.12.9",
                    "libraries": {"torch": "2.4.0", "numpy": "2.1.1"},
                }
            )
            + "\n"
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    py_ver, libs = sandbox_runner.inspect_runtime_metadata(
        "python:3.12-slim",
        image_digest="python@sha256:testdigest",
    )
    assert py_ver == "3.12.9"
    assert list(libs.items()) == [("numpy", "2.1.1"), ("torch", "2.4.0")]
    assert calls == 1

    # Second call with same digest hits cache without spawning Docker.
    py_ver2, libs2 = sandbox_runner.inspect_runtime_metadata(
        "python:3.12-slim",
        image_digest="python@sha256:testdigest",
    )
    assert py_ver2 == "3.12.9"
    assert libs2 == {"numpy": "2.1.1", "torch": "2.4.0"}
    assert calls == 1


def test_inspect_runtime_metadata_falls_back_when_docker_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sandbox_runner._RUNTIME_META_CACHE.clear()
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_kw: _completed(returncode=1),
    )
    py_ver, libs = sandbox_runner.inspect_runtime_metadata(
        "python:3.12-slim",
        image_digest="python@sha256:faildigest",
    )
    assert py_ver == "unknown"
    assert libs == {}


def test_execute_trial_produces_complete_contract_bundle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir(parents=True)
    train_py = workspace / "train.py"
    train_py.write_text("print('METRIC=0.91')\n", encoding="utf-8")
    expected_code_sha = hashlib.sha256(train_py.read_bytes()).hexdigest()

    monkeypatch.setattr(
        "Engine.executor.run_in_sandbox",
        lambda _spec, cancel_event=None: {
            "exit_code": 0,
            "timed_out": False,
            "metric": 0.91,
            "stdout_path": str(workspace / "outputs" / "trial.stdout.log"),
            "artifacts": [],
            "duration_s": 1.25,
        },
    )
    monkeypatch.setattr(
        "Engine.executor.inspect_image_digest",
        lambda _img: "python@sha256:deadbeef",
    )
    monkeypatch.setattr(
        "Engine.executor.inspect_runtime_metadata",
        lambda _img, image_digest=None: ("3.12.8", {"numpy": "2.0.1"}),
    )

    hardware: HardwareInfo = {
        "cpu_cores": 8,
        "ram_gb": 32.0,
        "gpus": [{"index": 0, "name": "RTX 4090", "vram_gb": 24.0}],
    }
    assignment = {
        "trial_id": "t-1",
        "attempt": 1,
        "image": "python:3.12-slim",
        "seed": 42,
        "params": {"lr": 0.001, "epochs": 3},
        "limits": {"cpu": 2.0, "ram_gb": 4.0, "pids": 128, "timeout_s": 60},
        "requirements": {"requires_gpu": True},
    }

    res = execute_trial(
        assignment,
        workspace,
        hardware,
        dataset_sha256="dataset-abc123",
    )

    assert res.ok is True
    assert res.bundle is not None
    expected_keys = {
        "code_sha256",
        "image_digest",
        "dataset_sha256",
        "seed",
        "params",
        "python_version",
        "libraries",
        "hardware",
        "started_at",
        "finished_at",
    }
    assert set(res.bundle.keys()) == expected_keys
    assert res.bundle["code_sha256"] == expected_code_sha
    assert res.bundle["image_digest"] == "python@sha256:deadbeef"
    assert res.bundle["dataset_sha256"] == "dataset-abc123"
    assert res.bundle["seed"] == 42
    assert res.bundle["params"] == {"lr": 0.001, "epochs": 3}
    assert res.bundle["python_version"] == "3.12.8"
    assert res.bundle["libraries"] == {"numpy": "2.0.1"}
    assert res.bundle["hardware"] == {
        "cpu_cores": 8,
        "ram_gb": 32.0,
        "gpu": "RTX 4090",
    }
    assert res.gpu_seconds == pytest.approx(1.25)

    validated = Bundle.model_validate(res.bundle)
    assert validated.image_digest == "python@sha256:deadbeef"
    assert validated.python_version == "3.12.8"
    assert validated.libraries == {"numpy": "2.0.1"}


def test_execute_trial_respects_gpu_index_and_resolves_digest_before_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir(parents=True)
    (workspace / "train.py").write_text("print('METRIC=0.5')\n", encoding="utf-8")

    events: list[str] = []
    seen_gpu_index: int | None = None

    def fake_digest(_img: str) -> str:
        events.append("digest")
        return "python@sha256:1234"

    def fake_meta(_img: str, image_digest: str | None = None) -> tuple[str, dict[str, str]]:
        events.append("meta")
        return "3.12.8", {}

    def fake_sandbox(spec: dict[str, Any], cancel_event: Any = None) -> dict[str, Any]:
        nonlocal seen_gpu_index
        events.append("run")
        seen_gpu_index = spec["gpu_index"]
        return {
            "exit_code": 0,
            "timed_out": False,
            "metric": 0.5,
            "stdout_path": str(workspace / "outputs" / "trial.stdout.log"),
            "artifacts": [],
            "duration_s": 2.0,
        }

    monkeypatch.setattr("Engine.executor.inspect_image_digest", fake_digest)
    monkeypatch.setattr("Engine.executor.inspect_runtime_metadata", fake_meta)
    monkeypatch.setattr("Engine.executor.run_in_sandbox", fake_sandbox)

    hardware: HardwareInfo = {
        "cpu_cores": 8,
        "ram_gb": 32.0,
        "gpus": [
            {"index": 0, "name": "GPU-0", "vram_gb": 16.0},
            {"index": 1, "name": "GPU-1", "vram_gb": 16.0},
        ],
    }
    res = execute_trial(
        {
            "trial_id": "t-2",
            "attempt": 1,
            "image": "python:3.12-slim",
            "requirements": {"requires_gpu": True},
        },
        workspace,
        hardware,
        gpu_index=1,
    )
    assert res.ok is True
    assert events == ["digest", "meta", "run"]
    assert seen_gpu_index == 1
    assert res.bundle is not None
    assert res.bundle["hardware"]["gpu"] == "GPU-1"
