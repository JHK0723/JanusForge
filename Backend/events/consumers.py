"""The consumers service (A11): every RabbitMQ consumer plus the lease reaper.

Run it with ``python -m Backend.events.consumers``. It needs ``DATABASE_URL``,
``AMQP_URL`` and ``EVENTS_MODE=rabbitmq`` (Contract.md section 12). Several
instances are safe: receipts make handling idempotent and the reaper locks rows
with SKIP LOCKED.
"""

from __future__ import annotations

import logging
import threading

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg_pool import ConnectionPool

from Backend.api.worker_api import make_pool
from Backend.events.broker import run_service
from Backend.events.consumer import run_consumer
from Backend.events.handlers import HANDLERS
from Backend.events.reaper import REAP_INTERVAL_SECONDS, reap_and_handle

log = logging.getLogger(__name__)


def reap_until(
    pool: ConnectionPool[Connection[DictRow]], stop: threading.Event, interval_s: float
) -> None:
    while not stop.is_set():
        try:
            reap_and_handle(pool, inline_events=False)
        except Exception:
            log.exception("lease reaper pass failed")
        stop.wait(interval_s)


def run_consumers(
    pool: ConnectionPool[Connection[DictRow]],
    amqp_url: str,
    stop: threading.Event,
    *,
    reap_interval_s: float = REAP_INTERVAL_SECONDS,
) -> None:
    """One thread per consumer and one for the reaper, until ``stop`` is set."""
    threads = [threading.Thread(target=reap_until, args=(pool, stop, reap_interval_s))]
    for by_consumer in HANDLERS.values():
        for queue, handler in by_consumer.items():
            args = (pool, amqp_url, queue, handler, stop)
            threads.append(threading.Thread(target=run_consumer, args=args, name=queue))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


def main() -> None:
    def service(database_url: str, amqp_url: str, stop: threading.Event) -> None:
        with make_pool(database_url) as pool:
            run_consumers(pool, amqp_url, stop)

    run_service(service)


if __name__ == "__main__":
    main()
