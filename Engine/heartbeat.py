"""Trial lease heartbeat background thread with fencing handling."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime

from Engine.backend_client import BackendClient, FencingError

logger = logging.getLogger("janus.worker.heartbeat")


def compute_heartbeat_interval(
    lease_expires_at: str | None,
    *,
    max_interval_s: float = 15.0,
    min_interval_s: float = 0.5,
    now: datetime | None = None,
) -> float:
    """Choose a heartbeat interval (~1/3 of remaining lease) bounded by [min, max]."""
    if not lease_expires_at:
        return max_interval_s
    try:
        parsed = datetime.fromisoformat(lease_expires_at.replace("Z", "+00:00"))
    except ValueError:
        return max_interval_s
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)

    current = now or datetime.now(UTC)
    remaining_s = (parsed - current).total_seconds()
    if remaining_s <= 0:
        return max_interval_s
    return max(min_interval_s, min(max_interval_s, remaining_s / 3.0))


def spawn_trial_heartbeat(
    client: BackendClient,
    trial_id: str,
    attempt: int,
    *,
    interval_s: float = 15.0,
    on_heartbeat: Callable[[str], None] | None = None,
    on_fencing_error: Callable[[FencingError], None] | None = None,
) -> tuple[threading.Thread, threading.Event]:
    """Start a daemon thread that extends the trial lease until stop_event is set.

    If the API rejects a heartbeat with stale_attempt or lease_lost (FencingError),
    the loop stops immediately and invokes on_fencing_error so the worker can abort
    the running trial and discard its outputs.
    """
    stop_event = threading.Event()

    def _run() -> None:
        while not stop_event.wait(interval_s):
            try:
                lease_expires_at = client.trial_heartbeat(trial_id, attempt)
                if on_heartbeat is not None:
                    on_heartbeat(lease_expires_at)
            except FencingError as exc:
                logger.warning(
                    "Trial %s attempt %s fenced during heartbeat (%s); stopping",
                    trial_id,
                    attempt,
                    exc.code,
                )
                stop_event.set()
                if on_fencing_error is not None:
                    on_fencing_error(exc)
                return
            except Exception as exc:
                logger.warning("Trial %s attempt %s heartbeat error: %s", trial_id, attempt, exc)

    thread = threading.Thread(
        target=_run,
        name=f"heartbeat-{trial_id[:8]}-{attempt}",
        daemon=True,
    )
    thread.start()
    return thread, stop_event
