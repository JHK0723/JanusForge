"""One event, and handling it once (Contract.md section 11). Used by both events modes.

``handle_once`` stores a receipt (consumer, event_id) in the same transaction
as the handler's work. A redelivered event finds the receipt and does nothing;
a handler that fails rolls its receipt back, so the event can be tried again.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg_pool import ConnectionPool


class BadEventError(Exception):
    """Not a valid envelope; delivering it again cannot help."""


@dataclass(frozen=True)
class Event:
    """The envelope of Contract.md section 11."""

    event_id: UUID
    type: str
    occurred_at: str
    request_id: str
    team_id: UUID
    study_id: UUID | None
    trial_id: UUID | None
    attempt: int | None
    payload: dict[str, Any]


# Does the work of one event inside the given transaction. It must not commit.
Handler = Callable[[Connection[DictRow], Event], None]


def event_from_envelope(raw: Any) -> Event:
    try:
        payload = raw["payload"]
        attempt = raw["attempt"]
        if not isinstance(payload, dict):
            raise TypeError("payload must be an object")
        if attempt is not None and type(attempt) is not int:
            raise TypeError("attempt must be an integer")
        return Event(
            event_id=UUID(raw["event_id"]),
            type=str(raw["type"]),
            occurred_at=str(raw["occurred_at"]),
            request_id=str(raw["request_id"]),
            team_id=UUID(raw["team_id"]),
            study_id=UUID(raw["study_id"]) if raw["study_id"] else None,
            trial_id=UUID(raw["trial_id"]) if raw["trial_id"] else None,
            attempt=attempt,
            payload=payload,
        )
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise BadEventError(f"not a valid event envelope: {type(exc).__name__}") from exc


def parse_event(body: bytes) -> Event:
    try:
        raw = json.loads(body)
    except ValueError as exc:
        raise BadEventError("not JSON") from exc
    return event_from_envelope(raw)


def handle_once(conn: Connection[DictRow], consumer: str, event: Event, handler: Handler) -> bool:
    """Handle the event unless this consumer already did; returns whether it ran.

    Runs in the caller's transaction. Two deliveries at the same time are safe:
    the second insert waits for the first transaction, then sees its receipt
    (or runs, if the first failed).
    """
    receipt = conn.execute(
        "insert into event_receipts (consumer, event_id, team_id) values (%s, %s, %s) "
        "on conflict do nothing returning event_id",
        (consumer, event.event_id, event.team_id),
    ).fetchone()
    if receipt is None:
        return False
    handler(conn, event)
    return True


def process_once(
    pool: ConnectionPool[Connection[DictRow]], consumer: str, event: Event, handler: Handler
) -> bool:
    """``handle_once`` in a transaction of its own."""
    with pool.connection() as conn:
        return handle_once(conn, consumer, event, handler)
