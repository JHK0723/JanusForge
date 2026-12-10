"""Persistence for registered worker identity ({worker_id, worker_token})."""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

_IDENTITY_FILENAME = ".worker_identity.json"


@dataclass(frozen=True)
class WorkerIdentity:
    """Registered worker credentials stored across restarts."""

    worker_id: str
    worker_token: str


def identity_path(workspace_dir: Path) -> Path:
    """Return the path to the worker identity file inside workspace_dir."""
    return workspace_dir / _IDENTITY_FILENAME


def save_identity(workspace_dir: Path, worker_id: str, worker_token: str) -> Path:
    """Persist worker_id and worker_token with restrictive 0600 permissions."""
    workspace_dir.mkdir(parents=True, exist_ok=True)
    path = identity_path(workspace_dir)
    payload = json.dumps({"worker_id": worker_id, "worker_token": worker_token})
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
    except Exception:
        with contextlib.suppress(OSError):
            os.close(fd)
        raise
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    return path


def load_identity(workspace_dir: Path) -> WorkerIdentity | None:
    """Load persisted worker identity, or return None if missing/invalid."""
    path = identity_path(workspace_dir)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    worker_id = raw.get("worker_id")
    worker_token = raw.get("worker_token")
    if (
        not isinstance(worker_id, str)
        or not worker_id.strip()
        or not isinstance(worker_token, str)
        or not worker_token.strip()
    ):
        return None
    return WorkerIdentity(worker_id=worker_id, worker_token=worker_token)
