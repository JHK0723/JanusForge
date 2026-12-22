"""One RabbitMQ consumer: idempotent (A10), with capped retries (A11).

What happens to a message:
- handled, or a duplicate: acknowledged after the commit;
- the handler raised: a copy waits in a retry queue (5 s, 30 s, then 2 min) and
  comes back to this queue; after the last retry it goes to ``<queue>.dead``;
- not a valid event: straight to ``<queue>.dead``;
- database unreachable: not acknowledged. The consumer waits for the database
  and the broker delivers the message again.

The copy is confirmed by the broker before the original is acknowledged, so a
crash in between can duplicate a message but not lose it.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import pika
import psycopg
from pika.adapters.blocking_connection import BlockingChannel
from psycopg import Connection
from psycopg.rows import DictRow
from psycopg_pool import ConnectionPool

from Backend.events.broker import DEAD_EXCHANGE, connect, run_with_reconnect
from Backend.events.event import BadEventError, Handler, parse_event, process_once

log = logging.getLogger(__name__)

PREFETCH = 10
STOP_CHECK_SECONDS = 1.0

ATTEMPT_HEADER = "x-janus-attempt"
ERROR_HEADER = "x-janus-error"


@dataclass(frozen=True)
class RetryStep:
    """A retry exchange in definitions.json and how long a message waits there."""

    exchange: str
    delay_s: float


RETRY_STEPS = (
    RetryStep("janus.retry.5s", 5),
    RetryStep("janus.retry.30s", 30),
    RetryStep("janus.retry.2m", 120),
)


def attempt_of(properties: pika.BasicProperties) -> int:
    value = (properties.headers or {}).get(ATTEMPT_HEADER)
    return value if type(value) is int and value > 0 else 1


def forward_failed(
    channel: BlockingChannel,
    queue: str,
    properties: pika.BasicProperties,
    body: bytes,
    error: Exception,
    retry_steps: Sequence[RetryStep] = RETRY_STEPS,
) -> bool:
    """Send a copy to the next retry step or the dead-letter queue; returns True if dead."""
    attempt = attempt_of(properties)
    dead = isinstance(error, BadEventError) or attempt > len(retry_steps)
    step = None if dead else retry_steps[attempt - 1]
    channel.basic_publish(
        exchange=step.exchange if step else DEAD_EXCHANGE,
        # The retry queue hands the message to the queue its routing key names.
        routing_key=queue,
        body=body,
        properties=pika.BasicProperties(
            content_type=properties.content_type,
            delivery_mode=2,
            message_id=properties.message_id,
            type=properties.type,
            expiration=str(int(step.delay_s * 1000)) if step else None,
            headers={
                ATTEMPT_HEADER: attempt if dead else attempt + 1,
                ERROR_HEADER: type(error).__name__,
            },
        ),
        mandatory=True,
    )
    return dead


def run_consumer(
    pool: ConnectionPool[Connection[DictRow]],
    amqp_url: str,
    queue: str,
    handler: Handler,
    stop: threading.Event,
    *,
    retry_steps: Sequence[RetryStep] = RETRY_STEPS,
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
            channel.confirm_delivery()
            channel.basic_qos(prefetch_count=PREFETCH)
            for method, properties, body in channel.consume(
                queue, inactivity_timeout=STOP_CHECK_SECONDS
            ):
                if stop.is_set():
                    break
                working()
                if method is None or method.delivery_tag is None:
                    continue
                if properties is None or body is None:
                    continue
                try:
                    process_once(pool, queue, parse_event(body), handler)
                except psycopg.OperationalError:
                    raise
                except Exception as exc:
                    dead = forward_failed(channel, queue, properties, body, exc, retry_steps)
                    log.exception(
                        "event dead-lettered" if dead else "event will be retried",
                        extra={
                            "queue": queue,
                            "event_id": properties.message_id,
                            "delivery_attempt": attempt_of(properties),
                        },
                    )
                channel.basic_ack(method.delivery_tag)
        finally:
            if connection.is_open:
                connection.close()  # unacknowledged messages go back to the queue

    run_with_reconnect(f"consumer {queue}", session, stop)
