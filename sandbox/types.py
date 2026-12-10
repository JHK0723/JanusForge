"""Sandbox runner types (Contract.md section 9)."""

from __future__ import annotations

from typing import TypedDict


class RunLimits(TypedDict):
    """Resource limits applied to a sandboxed trial container."""

    cpus: float
    memory_gb: float
    pids: int
    timeout_s: int


class RunSpec(TypedDict):
    """Input specification for running a trial inside the Docker sandbox."""

    image: str
    workdir: str
    command: list[str]
    env: dict[str, str]
    limits: RunLimits
    gpu_index: int | None


class RunResult(TypedDict):
    """Outcome returned by the sandbox runner."""

    exit_code: int
    timed_out: bool
    metric: float | None
    stdout_path: str
    artifacts: list[str]
    duration_s: float
