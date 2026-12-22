"""Hardened Docker sandbox runner (Contract.md section 9)."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

from sandbox.images import CURATED_IMAGES, validate_image
from sandbox.types import RunResult, RunSpec

METRIC_PATTERN = re.compile(r"METRIC\s*=\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)")
ALLOWED_ARTIFACT_EXTS = frozenset(
    {".png", ".jpg", ".jpeg", ".svg", ".gif", ".webp", ".log", ".txt"}
)
_SANDBOX_UID_GID = "65534:65534"
MAX_STDOUT_BYTES = 10 * 1024 * 1024  # 10 MiB
_READ_CHUNK_BYTES = 64 * 1024
_MAX_LINE_CARRY_BYTES = 4096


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


def _docker_executable() -> str:
    return shutil.which("docker") or "docker"


def _docker_host_env() -> dict[str, str]:
    """Minimal host env for invoking docker CLI without leaking worker secrets."""
    env: dict[str, str] = {}
    for key in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "DOCKER_HOST", "DOCKER_CONTEXT"):
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    return env


_RUNTIME_META_CACHE: dict[str, tuple[str, dict[str, str]]] = {}
_RUNTIME_META_LOCK = threading.Lock()
_logger = logging.getLogger("janus.sandbox.runner")


def inspect_image_digest(image: str, timeout_s: float = 5.0) -> str:
    """Return the pinned image digest from Docker, or 'unknown' if unavailable."""
    validate_image(image)
    try:
        proc = subprocess.run(  # noqa: S603
            [
                _docker_executable(),
                "image",
                "inspect",
                image,
                "--format",
                "{{json .RepoDigests}}|{{.Id}}",
            ],
            env=_docker_host_env(),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        _logger.warning("Could not inspect image digest for %s: %s", image, exc)
        return "unknown"
    if proc.returncode != 0:
        _logger.warning("Docker image inspect failed for %s (exit %s)", image, proc.returncode)
        return "unknown"
    raw = proc.stdout.strip()
    if "|" not in raw:
        return raw or "unknown"
    repo_digests_raw, image_id = raw.split("|", 1)
    try:
        repo_digests = json.loads(repo_digests_raw)
    except json.JSONDecodeError:
        repo_digests = []
    if isinstance(repo_digests, list) and repo_digests:
        first = str(repo_digests[0]).strip()
        if first:
            return first
    cleaned_id = image_id.strip()
    return cleaned_id or "unknown"


def inspect_runtime_metadata(
    image: str,
    *,
    image_digest: str | None = None,
    timeout_s: float = 15.0,
) -> tuple[str, dict[str, str]]:
    """Inspect container Python version and installed libraries, cached by digest."""
    validate_image(image)
    cache_key = image_digest or inspect_image_digest(image)
    with _RUNTIME_META_LOCK:
        cached = _RUNTIME_META_CACHE.get(cache_key)
        if cached is not None:
            return cached[0], dict(cached[1])

    probe_script = (
        "import importlib.metadata as m, json, platform; "
        "libs = {d.metadata['Name']: d.version for d in m.distributions() "
        "if d.metadata.get('Name')}; "
        "print(json.dumps({'python_version': platform.python_version(), "
        "'libraries': dict(sorted(libs.items()))}))"
    )
    cmd = [
        _docker_executable(),
        "run",
        "--rm",
        "--network",
        "none",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=16m",  # noqa: S108
        "--user",
        _sandbox_user(),
        "--memory",
        "128m",
        "--cpus",
        "0.5",
        "--pids-limit",
        "16",
        image,
        "python",
        "-c",
        probe_script,
    ]
    try:
        proc = subprocess.run(  # noqa: S603
            cmd,
            env=_docker_host_env(),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        _logger.warning("Runtime metadata probe failed for %s: %s", image, exc)
        return "unknown", {}
    if proc.returncode != 0:
        _logger.warning("Runtime metadata probe exited %s for %s", proc.returncode, image)
        return "unknown", {}
    try:
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        _logger.warning("Malformed runtime metadata output for %s: %s", image, exc)
        return "unknown", {}
    if not isinstance(payload, dict):
        return "unknown", {}
    py_ver = str(payload.get("python_version") or "unknown")
    raw_libs = payload.get("libraries")
    libs: dict[str, str] = {}
    if isinstance(raw_libs, dict):
        libs = {str(k): str(v) for k, v in sorted(raw_libs.items())}
    with _RUNTIME_META_LOCK:
        _RUNTIME_META_CACHE[cache_key] = (py_ver, dict(libs))
    return py_ver, libs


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
        _docker_executable(),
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
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=256m",  # noqa: S108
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
        "--mount",
        f"type=bind,src={workdir},dst=/workspace",
        "-w",
        "/workspace",
    ]

    gpu_index = spec.get("gpu_index")
    if gpu_index is not None:
        if gpu_index < 0:
            raise ValueError(f"gpu_index must be >= 0, got {gpu_index}")
        cmd.extend(["--gpus", f"device={gpu_index}"])

    env_vars = dict(spec["env"])
    env_vars.setdefault("HOME", "/workspace")

    # Allow-list only: never pass the worker's own environment.
    for key, value in env_vars.items():
        if "=" in key or "\n" in key or "\0" in key:
            raise ValueError(f"Invalid env var name: {key!r}")
        cmd.extend(["-e", f"{key}={value}"])

    cmd.append(image)
    cmd.extend(command)
    return cmd


def _collect_artifacts(output_dir: Path) -> list[str]:
    """Collect regular, non-symlink, single-link allowed artifacts from output_dir."""
    try:
        dir_stat = output_dir.lstat()
    except OSError:
        return []

    if stat.S_ISLNK(dir_stat.st_mode) or not stat.S_ISDIR(dir_stat.st_mode):
        return []

    real_output_dir = output_dir.resolve()
    artifacts: list[str] = []
    for entry in sorted(output_dir.iterdir()):
        try:
            entry_stat = entry.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(entry_stat.st_mode) or not stat.S_ISREG(entry_stat.st_mode):
            continue
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        if reparse_flag and (getattr(entry_stat, "st_file_attributes", 0) & reparse_flag):
            continue
        if entry_stat.st_nlink > 1:
            continue
        if entry.resolve().parent != real_output_dir:
            continue
        if entry.suffix.lower() in ALLOWED_ARTIFACT_EXTS:
            artifacts.append(str(entry))
    return artifacts


def _force_remove_container(container_name: str) -> None:
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(  # noqa: S603
            [_docker_executable(), "rm", "-f", container_name],
            env=_docker_host_env(),
            capture_output=True,
            timeout=5.0,
            check=False,
        )


def _host_stdout_path(workdir: Path, container_name: str) -> Path:
    """Place stdout log outside the bind-mounted workdir so trials cannot symlink it."""
    parent = workdir.parent if workdir.parent.is_dir() else Path(tempfile.gettempdir())
    return parent / f"{container_name}.stdout.log"


def run_in_sandbox(
    spec: RunSpec,
    *,
    cancel_event: threading.Event | None = None,
    allowed_images: frozenset[str] = CURATED_IMAGES,
    max_stdout_bytes: int = MAX_STDOUT_BYTES,
) -> RunResult:
    """Execute a trial inside a hardened Docker container and return RunResult."""
    container_name = f"janus-trial-{uuid.uuid4().hex[:12]}"
    cmd = build_docker_command(spec, container_name, allowed_images=allowed_images)

    workdir = Path(spec["workdir"]).resolve()
    output_dir = workdir / "outputs"
    output_dir.mkdir(parents=True, exist_ok=True)
    stdout_path = _host_stdout_path(workdir, container_name)

    timeout_s = float(spec["limits"]["timeout_s"])
    t0 = time.monotonic()
    process = subprocess.Popen(  # noqa: S603
        cmd,
        env=_docker_host_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )

    last_metric: list[float | None] = [None]

    def _scan_line(raw: bytes) -> None:
        match = METRIC_PATTERN.search(raw.decode("utf-8", errors="replace"))
        if match:
            with contextlib.suppress(ValueError):
                last_metric[0] = float(match.group(1))

    def _drain_stdout() -> None:
        # Read fixed-size chunks, never whole lines: a trial that prints without
        # newlines must not make the worker buffer its output in memory.
        stream = process.stdout
        if stream is None:
            return
        written = 0
        truncated = False
        carry = b""
        with stdout_path.open("wb") as log_file:
            while chunk := os.read(stream.fileno(), _READ_CHUNK_BYTES):
                if not truncated:
                    room = max_stdout_bytes - written
                    log_file.write(chunk[:room])
                    written += min(room, len(chunk))
                    if len(chunk) > room:
                        log_file.write(b"\n[log truncated after max size]\n")
                        truncated = True
                *lines, carry = (carry + chunk).split(b"\n")
                for line in lines:
                    _scan_line(line)
                # Keep only the tail of an unfinished line: enough for a METRIC=.
                carry = carry[-_MAX_LINE_CARRY_BYTES:]
            if carry:
                _scan_line(carry)

    reader = threading.Thread(target=_drain_stdout, daemon=True)
    reader.start()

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
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        _force_remove_container(container_name)
        process.kill()
        process.wait()

    reader.join(timeout=5)
    duration_s = round(max(0.0, time.monotonic() - t0), 3)

    metric = None if (timed_out or cancelled) else last_metric[0]
    exit_code = process.returncode if process.returncode is not None else -1
    return RunResult(
        exit_code=exit_code,
        timed_out=timed_out,
        metric=metric,
        stdout_path=str(stdout_path),
        artifacts=_collect_artifacts(output_dir),
        duration_s=duration_s,
    )
