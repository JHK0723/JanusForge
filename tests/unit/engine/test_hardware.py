"""Unit and smoke tests for Engine/hardware.py (Task B5)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import requests

from Engine.backend_client import BackendClient
from Engine.config import WorkerSettings
from Engine.hardware import calculate_slots, detect_gpus, detect_hardware


def _fake_completed(stdout: str, returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["nvidia-smi"],
        returncode=returncode,
        stdout=stdout,
        stderr="",
    )


def test_detect_hardware_does_not_import_torch_in_fresh_process() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, Engine.hardware as h; "
                "h.detect_hardware(); "
                "assert 'torch' not in sys.modules"
            ),
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_detect_gpus_parses_all_gpus_and_sorts_by_index() -> None:
    stdout = "1, NVIDIA RTX A6000, 49140\n0, NVIDIA GeForce RTX 4090, 24576\n2, Tesla T4, 16384\n"
    gpus = detect_gpus(run_cmd=lambda *args, **kwargs: _fake_completed(stdout))

    assert gpus == [
        {"index": 0, "name": "NVIDIA GeForce RTX 4090", "vram_gb": 24.0},
        {"index": 1, "name": "NVIDIA RTX A6000", "vram_gb": 47.99},
        {"index": 2, "name": "Tesla T4", "vram_gb": 16.0},
    ]


def test_detect_gpus_respects_cuda_visible_devices(monkeypatch: pytest.MonkeyPatch) -> None:
    stdout = "0, NVIDIA GeForce RTX 4090, 24576\n1, NVIDIA RTX A6000, 49140\n2, Tesla T4, 16384\n"
    runner = lambda *args, **kwargs: _fake_completed(stdout)  # noqa: E731

    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "2,0")
    assert [g["index"] for g in detect_gpus(run_cmd=runner)] == [0, 2]

    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "1,-1")
    assert [g["index"] for g in detect_gpus(run_cmd=runner)] == [1]

    for disabled in ("", "-1", "none", "NoDevFiles"):
        monkeypatch.setenv("CUDA_VISIBLE_DEVICES", disabled)
        assert detect_gpus(run_cmd=runner) == []


def test_detect_gpus_handles_malformed_and_missing_nvidia_smi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    malformed = "bad line\n0, RTX 3080, [N/A]\n1, RTX 3090, 24576\n"
    assert detect_gpus(run_cmd=lambda *args, **kwargs: _fake_completed(malformed)) == [
        {"index": 1, "name": "RTX 3090", "vram_gb": 24.0}
    ]

    def raise_missing(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("nvidia-smi not found")

    assert detect_gpus(run_cmd=raise_missing) == []

    def raise_timeout(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd="nvidia-smi", timeout=5)

    assert detect_gpus(run_cmd=raise_timeout) == []
    assert detect_gpus(run_cmd=lambda *args, **kwargs: _fake_completed("", returncode=1)) == []


def test_detect_hardware_cpu_and_ram_fallbacks() -> None:
    hw = detect_hardware(
        run_cmd=lambda *args, **kwargs: _fake_completed(""),
        cpu_count_fn=lambda: None,
        total_memory_fn=lambda: 512 * 1024**2,
    )

    assert hw["cpu_cores"] == 1
    assert hw["ram_gb"] == 0.5
    assert hw["gpus"] == []


@pytest.mark.parametrize(
    ("hw", "max_slots", "expected"),
    [
        (
            {
                "cpu_cores": 16,
                "ram_gb": 32.0,
                "gpus": [{"index": 0, "name": "RTX", "vram_gb": 8.0}],
            },
            4,
            1,
        ),
        (
            {
                "cpu_cores": 32,
                "ram_gb": 128.0,
                "gpus": [
                    {"index": 0, "name": "A100", "vram_gb": 80.0},
                    {"index": 1, "name": "A100", "vram_gb": 80.0},
                    {"index": 2, "name": "A100", "vram_gb": 80.0},
                ],
            },
            4,
            3,
        ),
        (
            {
                "cpu_cores": 32,
                "ram_gb": 128.0,
                "gpus": [
                    {"index": 0, "name": "A100", "vram_gb": 80.0},
                    {"index": 1, "name": "A100", "vram_gb": 80.0},
                    {"index": 2, "name": "A100", "vram_gb": 80.0},
                ],
            },
            2,
            2,
        ),
        # 4-GPU box constrained by CPU/RAM (4 cores, 8 GB RAM -> 2 compute slots)
        (
            {
                "cpu_cores": 4,
                "ram_gb": 8.0,
                "gpus": [{"index": i, "name": "T4", "vram_gb": 16.0} for i in range(4)],
            },
            8,
            2,
        ),
        ({"cpu_cores": 16, "ram_gb": 16.0, "gpus": []}, 4, 4),
        ({"cpu_cores": 16, "ram_gb": 16.0, "gpus": []}, 1, 1),
        ({"cpu_cores": 16, "ram_gb": 4.0, "gpus": []}, 8, 2),
        ({"cpu_cores": 4, "ram_gb": 32.0, "gpus": []}, 8, 2),
        ({"cpu_cores": 1, "ram_gb": 0.5, "gpus": []}, 4, 1),
    ],
)
def test_calculate_slots_with_fake_hardware(
    hw: dict[str, Any], max_slots: int, expected: int
) -> None:
    assert calculate_slots(hw, max_slots=max_slots) == expected


def test_calculate_slots_reads_janus_max_slots_from_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JANUS_MAX_SLOTS", "3")
    hw = {"cpu_cores": 16, "ram_gb": 32.0, "gpus": []}

    assert calculate_slots(hw) == 3


def test_calculate_slots_invalid_max_slots_raises() -> None:
    with pytest.raises(ValueError, match="max_slots must be >= 1"):
        calculate_slots({"cpu_cores": 4, "ram_gb": 8.0, "gpus": []}, max_slots=0)


def test_live_hardware_detection_and_backend_client_smoke(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Smoke test running real host hardware detection and BackendClient wiring."""
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    monkeypatch.setenv("JANUS_MAX_SLOTS", "2")
    monkeypatch.setenv("JANUS_ENROLMENT_TOKEN", "smoke-enrol")

    hw = detect_hardware()
    slots = calculate_slots(hw)

    assert isinstance(hw["cpu_cores"], int) and hw["cpu_cores"] >= 1
    assert isinstance(hw["ram_gb"], float) and hw["ram_gb"] > 0
    assert isinstance(hw["gpus"], list)
    for gpu in hw["gpus"]:
        assert isinstance(gpu["index"], int) and gpu["index"] >= 0
        assert isinstance(gpu["name"], str) and gpu["name"]
        assert isinstance(gpu["vram_gb"], float) and gpu["vram_gb"] >= 0
    assert 1 <= slots <= 2

    settings = WorkerSettings(
        api_url="http://127.0.0.1:8000",
        enrolment_token="smoke-enrol",
        worker_token=None,
        workspace_dir=tmp_path,
        max_slots=2,
    )
    client = BackendClient(settings=settings)
    captured: dict[str, Any] = {}

    class _FakeResponse:
        def json(self) -> dict[str, str]:
            return {"worker_id": "11111111-1111-4111-8111-111111111111", "worker_token": "tok"}

    def fake_request(method: str, path: str, **kwargs: Any) -> requests.Response:
        captured["method"] = method
        captured["path"] = path
        captured["json"] = kwargs.get("json_body")
        return _FakeResponse()  # type: ignore[return-value]

    monkeypatch.setattr(client, "_request", fake_request)
    worker_id, worker_token = client.register_worker(name="smoke-box", hardware=hw, slots=slots)
    assert worker_id == "11111111-1111-4111-8111-111111111111"
    assert worker_token == "tok"
    assert captured["path"] == "/v1/workers/register"
    assert captured["json"]["hardware"] == hw
    assert captured["json"]["slots"] == slots
