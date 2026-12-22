"""``EVENTS_MODE=inline`` (A11): run the handlers from the outbox, without a broker.

The API dispatches a trial's event right after the result commits, and every
pending event on a timer. The timer retries a failed event and picks up events
whose API process died before it handled them. After ``MAX_ATTEMPTS`` failures
the row stays in ``outbox`` with ``last_error`` set and ``published_at`` null:
that is this mode's dead letter.
"""

from __future__ import annotations

import logging
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.rows import DictRow
from psycopg_pool import ConnectionPool

from Backend.events.event import event_from_envelope, handle_once
from Backend.events.handlers import HANDLERS

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 4  # as many as the consumers make
DISPATCH_BATCH = 500


def dispatch_event(pool: ConnectionPool[Connection[DictRow]], event_id: UUID) -> bool:
    """Run one pending event's handlers; returns whether all of them succeeded.

    One consumer's failure does not undo another's work: each runs in its own
    savepoint, and the receipts stop a retry from repeating what succeeded.
    """
    with pool.connection() as conn:
        row = conn.execute(
            "select id, routing_key, envelope from outbox "
            "where event_id = %s and published_at is null and publish_attempts < %s "
            "for update skip locked",
            (event_id, MAX_ATTEMPTS),
        ).fetchone()
        if row is None:  # handled already, given up on, or another process has it
            return False
        error: str | None = None
        for consumer, handler in HANDLERS.get(row["routing_key"], {}).items():
            try:
                with conn.transaction():
                    handle_once(conn, consumer, event_from_envelope(row["envelope"]), handler)
            except psycopg.OperationalError:
                raise  # the database, not the event: does not count as an attempt
            except Exception as exc:
                error = f"{consumer}: {type(exc).__name__}"
                log.exception(
                    "event handler failed", extra={"consumer": consumer, "event_id": str(event_id)}
                )
        conn.execute(
            "update outbox set publish_attempts = publish_attempts + 1, last_error = %s, "
            "published_at = case when %s then now() end where id = %s",
            (error, error is None, row["id"]),
        )
    return error is None


def dispatch_after_commit(pool: ConnectionPool[Connection[DictRow]], event_id: UUID) -> None:
    """``dispatch_event`` for a background task: the timer retries whatever fails here."""
    try:
        dispatch_event(pool, event_id)
    except Exception:
        log.exception("inline dispatch failed", extra={"event_id": str(event_id)})


def dispatch_pending(pool: ConnectionPool[Connection[DictRow]]) -> int:
    """Try every pending event once, oldest first; returns how many were handled."""
    handled = 0
    last_id = 0
    while True:
        with pool.connection() as conn:
            rows = conn.execute(
                "select id, event_id from outbox "
                "where published_at is null and publish_attempts < %s and id > %s "
                "order by id limit %s",
                (MAX_ATTEMPTS, last_id, DISPATCH_BATCH),
            ).fetchall()
        for row in rows:
            handled += dispatch_event(pool, row["event_id"])
            last_id = row["id"]
        if len(rows) < DISPATCH_BATCH:
            return handled
