"""Idempotent RabbitMQ consumer (A10). A11 and A16 plug their handlers in here.

``process_once`` stores a receipt (consumer, event_id) in the same transaction
as the handler's work. A redelivered event finds the receipt and does nothing;
a handler that fails rolls its receipt back, so the event can be tried again.

What happens to a message:
- handled, or a duplicate: acknowledged after the commit;
- unreadable, or the handler raised: rejected to ``<queue>.dead`` (A11 adds
  capped retries in between);
- database unreachable: not acknowledged. The consumer waits for the database
  and the broker delivers the message again.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.rows import DictRow
from psycopg_pool import ConnectionPool

from Backend.events.broker import connect, run_with_reconnect

log = logging.getLogger(__name__)

PREFETCH = 10
STOP_CHECK_SECONDS = 1.0


class BadEventError(Exception):
    """The message is not a valid envelope; delivering it again cannot help."""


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


def parse_event(body: bytes) -> Event:
    try:
        raw = json.loads(body)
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


def process_once(
    pool: ConnectionPool[Connection[DictRow]], consumer: str, event: Event, handler: Handler
) -> bool:
    """Handle the event unless this consumer already did; returns whether it ran.

    Two deliveries at the same time are safe: the second insert waits for the
    first transaction, then sees its receipt (or runs, if the first failed).
    """
    with pool.connection() as conn:
        receipt = conn.execute(
            "insert into event_receipts (consumer, event_id, team_id) values (%s, %s, %s) "
            "on conflict do nothing returning event_id",
            (consumer, event.event_id, event.team_id),
        ).fetchone()
        if receipt is None:
            return False
        handler(conn, event)
    return True


def run_consumer(
    pool: ConnectionPool[Connection[DictRow]],
    amqp_url: str,
    queue: str,
    handler: Handler,
    stop: threading.Event,
) -> None:
    """Consume ``queue`` until ``stop`` is set. The queue's name is the consumer's name."""

    def session(working: Callable[[], None]) -> None:
        # Database first: taking messages without one would only hand them back,
        # and the broker dead-letters a message returned too often.
        with pool.connection() as conn:
            conn.execute("select 1")
        connection = connect(amqp_url)
        try:
            channel = connection.channel()
            channel.basic_qos(prefetch_count=PREFETCH)
            working()
            for method, _, body in channel.consume(queue, inactivity_timeout=STOP_CHECK_SECONDS):
                if stop.is_set():
                    break
                if method is None or method.delivery_tag is None or body is None:
                    continue
                try:
                    process_once(pool, queue, parse_event(body), handler)
                except psycopg.OperationalError:
                    raise
                except Exception:
                    log.exception("event dead-lettered", extra={"queue": queue})
                    channel.basic_reject(method.delivery_tag, requeue=False)
                else:
                    channel.basic_ack(method.delivery_tag)
        finally:
            if connection.is_open:
                connection.close()  # unacknowledged messages go back to the queue

    run_with_reconnect(f"consumer {queue}", session, stop)
