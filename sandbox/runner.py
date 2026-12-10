"""Hardened Docker sandbox runner (Contract.md section 9)."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import Iterable
from pathlib import Path

from sandbox.images import CURATED_IMAGES, validate_image
from sandbox.types import RunResult, RunSpec

METRIC_PATTERN = re.compile(r"METRIC\s*=\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)")
ALLOWED_ARTIFACT_EXTS = frozenset(
    {".png", ".jpg", ".jpeg", ".svg", ".gif", ".webp", ".log", ".txt"}
)
_SANDBOX_UID_GID = "65534:65534"


def _sandbox_user() -> str:
    """Return non-root uid:gid matching the host user on POSIX so bind mounts are accessible."""
    getuid = getattr(os, "getuid", None)
    getgid = getattr(os, "getgid", None)
    if callable(getuid) and callable(getgid):
        uid = int(getuid())
        gid = int(getgid())
        if uid != 0:
            return f"{uid}:{gid}"
    return _SANDBOX_UID_GID


def _docker_host_env() -> dict[str, str]:
    """Minimal host env for invoking docker CLI without leaking worker secrets."""
    env: dict[str, str] = {}
    for key in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "DOCKER_HOST", "DOCKER_CONTEXT"):
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    return env


def _docker_executable() -> str:
    return shutil.which("docker") or "docker"


def is_docker_available(timeout_s: float = 3.0) -> bool:
    """Return True if the Docker CLI can reach a running daemon."""
    try:
        proc = subprocess.run(  # noqa: S603
            [_docker_executable(), "info", "--format", "{{.ServerVersion}}"],
            env=_docker_host_env(),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and bool(proc.stdout.strip())


def build_docker_command(
    spec: RunSpec,
    container_name: str,
    *,
    allowed_images: frozenset[str] = CURATED_IMAGES,
) -> list[str]:
    """Build a hardened `docker run` command from RunSpec."""
    image = validate_image(spec["image"], allowed_images=allowed_images)
    workdir = Path(spec["workdir"]).resolve()
    if not workdir.is_dir():
        raise ValueError(f"Sandbox workdir does not exist: {workdir}")

    command = list(spec["command"])
    if not command:
        raise ValueError("Sandbox command must not be empty")

    limits = spec["limits"]
    cpus = float(limits["cpus"])
    memory_gb = float(limits["memory_gb"])
    pids = int(limits["pids"])
    timeout_s = int(limits["timeout_s"])
    if cpus <= 0 or memory_gb <= 0 or pids < 1 or timeout_s < 1:
        raise ValueError("Sandbox limits (cpus, memory_gb, pids, timeout_s) must be positive")

    memory_mb = max(16, round(memory_gb * 1024))
    cmd = [
        "docker",
        "run",
        "--rm",
        "--init",
        "--name",
        container_name,
        "--network",
        "none",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--read-only",
        "--user",
        _sandbox_user(),
        "--cpus",
        f"{cpus:g}",
        "--memory",
        f"{memory_mb}m",
        "--memory-swap",
        f"{memory_mb}m",
        "--pids-limit",
        str(pids),
        "-v",
        f"{workdir}:/workspace:rw",
        "-w",
        "/workspace",
    ]

    gpu_index = spec.get("gpu_index")
    if gpu_index is not None:
        if gpu_index < 0:
            raise ValueError(f"gpu_index must be >= 0, got {gpu_index}")
        cmd.extend(["--gpus", f"device={gpu_index}"])

    # Allow-list only: never pass the worker's own environment.
    for key, value in spec["env"].items():
        if "=" in key or "\n" in key or "\0" in key:
            raise ValueError(f"Invalid env var name: {key!r}")
        cmd.extend(["-e", f"{key}={value}"])

    cmd.append(image)
    cmd.extend(command)
    return cmd


def _collect_artifacts(output_dir: Path) -> list[str]:
    if not output_dir.is_dir():
        return []
    return [
        str(entry)
        for entry in sorted(output_dir.iterdir())
        if entry.is_file() and entry.suffix.lower() in ALLOWED_ARTIFACT_EXTS
    ]


def _force_remove_container(container_name: str) -> None:
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(  # noqa: S603
            [_docker_executable(), "rm", "-f", container_name],
            env=_docker_host_env(),
            capture_output=True,
            timeout=5.0,
            check=False,
        )


def run_in_sandbox(
    spec: RunSpec,
    *,
    cancel_event: threading.Event | None = None,
    allowed_images: frozenset[str] = CURATED_IMAGES,
) -> RunResult:
    """Execute a trial inside a hardened Docker container and return RunResult."""
    container_name = f"janus-trial-{uuid.uuid4().hex[:12]}"
    cmd = build_docker_command(spec, container_name, allowed_images=allowed_images)

    workdir = Path(spec["workdir"]).resolve()
    output_dir = workdir / "outputs"
    output_dir.mkdir(parents=True, exist_ok=True)
    stdout_path = output_dir / "train.log"

    timeout_s = float(spec["limits"]["timeout_s"])
    t0 = time.monotonic()
    process = subprocess.Popen(  # noqa: S603
        cmd,
        env=_docker_host_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    timed_out = False
    cancelled = False
    while process.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            _force_remove_container(container_name)
            process.terminate()
            break
        if time.monotonic() - t0 > timeout_s:
            timed_out = True
            _force_remove_container(container_name)
            process.terminate()
            break
        time.sleep(0.05)

    try:
        raw_output, _ = process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        _force_remove_container(container_name)
        process.kill()
        raw_output, _ = process.communicate()

    duration_s = round(max(0.0, time.monotonic() - t0), 3)
    output_text = raw_output or ""
    stdout_path.write_text(output_text, encoding="utf-8")

    last_metric: float | None = None
    if not timed_out and not cancelled:
        lines: Iterable[str] = output_text.splitlines()
        for line in lines:
            match = METRIC_PATTERN.search(line)
            if match:
                with contextlib.suppress(ValueError):
                    last_metric = float(match.group(1))

    exit_code = process.returncode if process.returncode is not None else -1
    return RunResult(
        exit_code=exit_code,
        timed_out=timed_out,
        metric=last_metric,
        stdout_path=str(stdout_path),
        artifacts=_collect_artifacts(output_dir),
        duration_s=duration_s,
    )
