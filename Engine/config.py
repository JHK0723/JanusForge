"""Worker configuration loaded from environment variables (Contract section 12)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class WorkerSettings:
    """Typed settings for the JanusForge worker agent."""

    api_url: str
    enrolment_token: str | None
    worker_token: str | None
    workspace_dir: Path
    max_slots: int

    def __repr__(self) -> str:
        return (
            "WorkerSettings("
            f"api_url={self.api_url!r}, "
            f"enrolment_token={'***' if self.enrolment_token else None}, "
            f"worker_token={'***' if self.worker_token else None}, "
            f"workspace_dir={self.workspace_dir!r}, "
            f"max_slots={self.max_slots!r}"
            ")"
        )


def _parse_positive_int(raw: str | None, default: int, name: str) -> int:
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc
    if value < 1:
        raise ValueError(f"{name} must be >= 1, got {value}")
    return value


def load_settings() -> WorkerSettings:
    """Load worker settings from environment variables.

    Environment variables (Contract.md section 12):
    - JANUS_API_URL
    - JANUS_ENROLMENT_TOKEN
    - JANUS_WORKER_TOKEN
    - JANUS_WORKSPACE_DIR
    - JANUS_MAX_SLOTS
    """
    api_url = os.getenv("JANUS_API_URL", "http://localhost:8000").strip().rstrip("/")
    if not api_url:
        raise ValueError("JANUS_API_URL must not be empty")

    enrolment_token = os.getenv("JANUS_ENROLMENT_TOKEN") or None
    worker_token = os.getenv("JANUS_WORKER_TOKEN") or None
    workspace_dir = Path(os.getenv("JANUS_WORKSPACE_DIR", "./workspace"))
    max_slots = _parse_positive_int(
        os.getenv("JANUS_MAX_SLOTS"), default=1, name="JANUS_MAX_SLOTS"
    )

    return WorkerSettings(
        api_url=api_url,
        enrolment_token=enrolment_token,
        worker_token=worker_token,
        workspace_dir=workspace_dir,
        max_slots=max_slots,
    )
