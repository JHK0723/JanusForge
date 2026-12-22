"""Outbox relay (A10): publish pending ``outbox`` rows to RabbitMQ.

Run it with ``python -m Backend.events.relay``. It needs ``DATABASE_URL``,
``AMQP_URL`` and ``EVENTS_MODE=rabbitmq`` (Contract.md section 12).

A row gets ``published_at`` only after the broker confirmed the message, so no
event is lost. If the relay dies between the confirm and the commit, the row is
published again: delivery is at least once and consumers dedupe on ``event_id``.
Several relays are safe, because rows are locked with SKIP LOCKED. Order is not
guaranteed; handlers work from database state, not from the order of events.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable

import pika
from pika.adapters.blocking_connection import BlockingChannel
from pika.exceptions import NackError, UnroutableError
from psycopg import Connection
from psycopg.rows import DictRow
from psycopg_pool import ConnectionPool

from Backend.api.worker_api import make_pool
from Backend.events.broker import (
    EXCHANGE,
    amqp_url_from_env,
    connect,
    run_with_reconnect,
    stop_on_signals,
)

log = logging.getLogger(__name__)

RELAY_BATCH = 100
RELAY_INTERVAL_SECONDS = 1.0

# Events with a queue in definitions.json. If the broker cannot route one of
# these, the topology is missing: keep the row and try again. The other events
# have no consumer yet (dispatcher and stream: A13), so the broker drops them.
ROUTED_KEYS = frozenset({"trial.finished"})


def publish_pending(
    conn: Connection[DictRow], channel: BlockingChannel, *, limit: int = RELAY_BATCH
) -> tuple[int, int]:
    """Publish up to ``limit`` pending rows; returns (published, refused).

    ``channel`` must be in confirm mode. A row the broker refuses keeps its
    error and moves behind the others, so it cannot block the queue. A lost
    connection is raised, after the rows confirmed so far are marked as sent.
    """
    published: list[int] = []
    refused = 0
    try:
        with conn.transaction():
            rows = conn.execute(
                """
                select id, event_id, routing_key, envelope from outbox
                where published_at is null
                order by publish_attempts, id
                limit %s
                for update skip locked
                """,
                (limit,),
            ).fetchall()
            lost: Exception | None = None
            for row in rows:
                key = row["routing_key"]
                try:
                    channel.basic_publish(
                        exchange=EXCHANGE,
                        routing_key=key,
                        body=json.dumps(row["envelope"]).encode(),
                        properties=pika.BasicProperties(
                            content_type="application/json",
                            delivery_mode=2,  # survives a broker restart
                            message_id=str(row["event_id"]),
                            type=key,
                        ),
                        mandatory=key in ROUTED_KEYS,
                    )
                except (UnroutableError, NackError) as exc:
                    refused += 1
                    conn.execute(
                        "update outbox set publish_attempts = publish_attempts + 1, "
                        "last_error = %s where id = %s",
                        (type(exc).__name__, row["id"]),
                    )
                except Exception as exc:
                    lost = exc
                    break
                else:
                    published.append(row["id"])
            if published:
                conn.execute(
                    "update outbox set published_at = now(), last_error = null, "
                    "publish_attempts = publish_attempts + 1 where id = any(%s)",
                    (published,),
                )
    finally:
        if published or refused:
            log.info("outbox pass", extra={"published": len(published), "refused": refused})
    if refused:
        log.error("the broker refused %d events; are the definitions loaded?", refused)
    if lost is not None:
        raise lost
    return len(published), refused


def run_relay(
    pool: ConnectionPool[Connection[DictRow]],
    amqp_url: str,
    stop: threading.Event,
    *,
    interval_s: float = RELAY_INTERVAL_SECONDS,
) -> None:
    """Relay until ``stop`` is set, reconnecting after a broker or database outage."""

    def session(working: Callable[[], None]) -> None:
        connection = connect(amqp_url)
        try:
            channel = connection.channel()
            channel.confirm_delivery()
            while not stop.is_set():
                with pool.connection() as conn:
                    published, _ = publish_pending(conn, channel)
                working()
                if published < RELAY_BATCH:
                    connection.sleep(interval_s)  # also answers broker heartbeats
        finally:
            if connection.is_open:
                connection.close()

    run_with_reconnect("outbox relay", session, stop)


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    logging.getLogger("pika").setLevel(logging.CRITICAL)  # run_with_reconnect reports errors
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise SystemExit("DATABASE_URL is not set")
    if os.environ.get("EVENTS_MODE", "inline") != "rabbitmq":
        raise SystemExit("the relay only runs with EVENTS_MODE=rabbitmq")
    stop = stop_on_signals()
    with make_pool(database_url) as pool:
        run_relay(pool, amqp_url_from_env(), stop)


if __name__ == "__main__":
    main()
