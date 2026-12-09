"""Hardware detection and slot calculation for the JanusForge worker.

Detects CPU cores, system RAM, and all NVIDIA GPUs without importing torch,
returning the hardware schema defined in docs/Contract.md section 6:
    {"cpu_cores": int, "ram_gb": float, "gpus": [{"index": int, "name": str, "vram_gb": float}]}
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from typing import Any, TypedDict

import psutil

from Engine.config import load_settings

_NVIDIA_SMI_CMD = [
    "nvidia-smi",
    "--query-gpu=index,name,memory.total",
    "--format=csv,noheader,nounits",
]
_CORES_PER_CPU_SLOT = 2
_RAM_GB_PER_CPU_SLOT = 2.0


class GpuInfo(TypedDict):
    """Contract §6 GPU entry."""

    index: int
    name: str
    vram_gb: float


class HardwareInfo(TypedDict):
    """Contract §6 hardware payload."""

    cpu_cores: int
    ram_gb: float
    gpus: list[GpuInfo]


def _parse_nvidia_smi_output(stdout: str) -> list[GpuInfo]:
    """Parse `nvidia-smi --query-gpu=index,name,memory.total` CSV lines."""
    gpus: list[GpuInfo] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line or "," not in line:
            continue
        index_str, rest = line.split(",", 1)
        if "," not in rest:
            continue
        name_str, mem_str = rest.rsplit(",", 1)
        try:
            index = int(index_str.strip())
            mem_mib = float(mem_str.strip())
        except ValueError:
            continue
        name = name_str.strip()
        if not name or index < 0 or mem_mib < 0:
            continue
        gpus.append(
            GpuInfo(
                index=index,
                name=name,
                vram_gb=round(mem_mib / 1024.0, 2),
            )
        )
    gpus.sort(key=lambda gpu: gpu["index"])
    return gpus


def detect_gpus(
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[GpuInfo]:
    """Detect all NVIDIA GPUs via nvidia-smi without importing torch."""
    try:
        result = run_cmd(
            _NVIDIA_SMI_CMD,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []

    if result.returncode != 0 or not result.stdout:
        return []
    return _parse_nvidia_smi_output(result.stdout)


def detect_hardware(
    *,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    cpu_count_fn: Callable[[], int | None] | None = None,
    total_memory_fn: Callable[[], int] | None = None,
) -> HardwareInfo:
    """Detect CPU cores, RAM (GB), and all GPUs matching Contract.md section 6."""
    if cpu_count_fn is None:
        raw_cores = psutil.cpu_count(logical=True) or os.cpu_count()
    else:
        raw_cores = cpu_count_fn()
    cpu_cores = max(1, int(raw_cores or 1))

    if total_memory_fn is None:
        total_bytes = int(psutil.virtual_memory().total)
    else:
        total_bytes = int(total_memory_fn())
    ram_gb = round(max(0, total_bytes) / (1024**3), 2)

    gpus = detect_gpus(run_cmd=run_cmd)
    return HardwareInfo(cpu_cores=cpu_cores, ram_gb=ram_gb, gpus=gpus)


def calculate_slots(
    hw: Mapping[str, Any], max_slots: int | None = None
) -> int:
    """Compute concurrent trial slots from detected hardware and JANUS_MAX_SLOTS.

    - GPU machines: 1 slot per detected GPU, capped by max_slots.
    - CPU-only machines: 1 slot per 2 CPU cores and 2 GB RAM (floor 1),
      capped by max_slots.
    """
    if max_slots is None:
        max_slots = load_settings().max_slots
    if max_slots < 1:
        raise ValueError(f"max_slots must be >= 1, got {max_slots}")

    gpus_raw = hw.get("gpus")
    gpus: Sequence[Any] = gpus_raw if isinstance(gpus_raw, Sequence) else ()
    if len(gpus) > 0:
        hardware_slots = len(gpus)
    else:
        cpu_cores = max(1, int(hw.get("cpu_cores") or 1))
        ram_gb = max(0.0, float(hw.get("ram_gb") or 0.0))
        cpu_slots = max(1, cpu_cores // _CORES_PER_CPU_SLOT)
        ram_slots = max(1, int(ram_gb // _RAM_GB_PER_CPU_SLOT))
        hardware_slots = min(cpu_slots, ram_slots)

    return max(1, min(hardware_slots, max_slots))
