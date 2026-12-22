"""Shared pieces of the RabbitMQ side (A10): names, connection, retry loop.

The exchanges, queues and bindings themselves live in
``infra/rabbitmq/definitions.json``, which the broker loads. This code never
declares them, so there is one place to read the topology.
"""

from __future__ import annotations

import logging
import os
import signal
import threading
from collections.abc import Callable

import pika

log = logging.getLogger(__name__)

EXCHANGE = "janus.events"
DEAD_EXCHANGE = "janus.dead"
RETRY_MIN_SECONDS = 1.0
RETRY_MAX_SECONDS = 30.0


def connect(amqp_url: str) -> pika.BlockingConnection:
    return pika.BlockingConnection(pika.URLParameters(amqp_url))


def run_with_reconnect(
    name: str,
    session: Callable[[Callable[[], None]], None],
    stop: threading.Event,
    *,
    retry_min_s: float = RETRY_MIN_SECONDS,
    retry_max_s: float = RETRY_MAX_SECONDS,
) -> None:
    """Run ``session`` until ``stop`` is set, starting it again after any error.

    ``session`` calls the function it is given once it is up and working, which
    resets the wait between retries.
    """
    delay = retry_min_s

    def working() -> None:
        nonlocal delay
        delay = retry_min_s

    while not stop.is_set():
        try:
            session(working)
        except Exception as exc:
            # The type only: a connection error's text may quote the URL.
            log.warning("%s stopped with %s; retrying in %.0f s", name, type(exc).__name__, delay)
            log.debug("%s error", name, exc_info=True)
            stop.wait(delay)
            delay = min(delay * 2, retry_max_s)


def stop_on_signals() -> threading.Event:
    """An event that SIGTERM and SIGINT set, so the current message can finish."""
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    return stop


def run_service(service: Callable[[str, str, threading.Event], None]) -> None:
    """Start a service process: check its settings, then run it until SIGTERM or SIGINT."""
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    logging.getLogger("pika").setLevel(logging.CRITICAL)  # run_with_reconnect reports errors
    if os.environ.get("EVENTS_MODE", "inline") != "rabbitmq":
        raise SystemExit("this service only runs with EVENTS_MODE=rabbitmq")
    settings = [os.environ.get(name, "") for name in ("DATABASE_URL", "AMQP_URL")]
    if not all(settings):
        raise SystemExit("DATABASE_URL and AMQP_URL must be set")
    service(settings[0], settings[1], stop_on_signals())
