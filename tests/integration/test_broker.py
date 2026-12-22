"""A10 end to end against a real RabbitMQ 4 with the management plugin.

Loads infra/rabbitmq/definitions.json and purges its queues, so use a throwaway
broker. Skips without TEST_AMQP_URL and TEST_RABBITMQ_API.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pika
import pytest
from pika.adapters.blocking_connection import BlockingChannel
from psycopg import Connection
from psycopg.rows import DictRow

from Backend.events import broker
from Backend.events.consumer import Event, run_consumer
from Backend.events.outbox import write_outbox
from Backend.events.relay import publish_pending, run_relay
from tests.integration.test_outbox_relay import Pool, add_events, new_team, pending, pool, renames

__all__ = ["pool"]  # the fixture

DEFINITIONS = Path(__file__).resolve().parents[2] / "infra" / "rabbitmq" / "definitions.json"
QUEUES = [q["name"] for q in json.loads(DEFINITIONS.read_text(encoding="utf-8"))["queues"]]


def call_api(method: str, path: str, body: bytes | None = None) -> bytes:
    params = pika.URLParameters(os.environ["TEST_AMQP_URL"])
    creds = params.credentials
    assert isinstance(creds, pika.PlainCredentials)
    login = base64.b64encode(f"{creds.username}:{creds.password}".encode()).decode()
    request = urllib.request.Request(  # noqa: S310 - a fixed test broker
        os.environ["TEST_RABBITMQ_API"] + path,
        data=body,
        method=method,
        headers={"Authorization": f"Basic {login}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
        data: bytes = response.read()
    return data


@pytest.fixture
def amqp_url() -> str:
    url = os.environ.get("TEST_AMQP_URL")
    if not url or not os.environ.get("TEST_RABBITMQ_API"):
        pytest.skip("TEST_AMQP_URL and TEST_RABBITMQ_API are not set")
    call_api("POST", "/api/definitions", DEFINITIONS.read_bytes())
    with open_channel(url) as channel:
        for name in QUEUES:
            channel.queue_purge(name)
    return url


@contextmanager
def open_channel(url: str) -> Iterator[BlockingChannel]:
    connection = broker.connect(url)
    try:
        yield connection.channel()
    finally:
        connection.close()


@contextmanager
def running(target: Callable[..., None], *args: Any, **kwargs: Any) -> Iterator[None]:
    stop = threading.Event()
    thread = threading.Thread(target=target, args=(*args, stop), kwargs=kwargs)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=20)
        assert not thread.is_alive()


def wait_for(check: Callable[[], bool], timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.1)


def take(url: str, queue: str) -> list[dict[str, Any]]:
    """Remove and return every message now in the queue."""
    messages: list[dict[str, Any]] = []
    with open_channel(url) as channel:
        while True:
            method, _, body = channel.basic_get(queue, auto_ack=True)
            if method is None or body is None:
                return messages
            messages.append(json.loads(body))


def relay_all(pool: Pool, url: str) -> tuple[int, int]:
    with open_channel(url) as channel, pool.connection() as conn:
        channel.confirm_delivery()
        return publish_pending(conn, channel)


def rename(conn: Connection[DictRow], event: Event) -> None:
    conn.execute("update teams set name = name || '+' where id = %s", (event.team_id,))


def test_relay_delivers_trial_finished_to_every_queue(pool: Pool, amqp_url: str) -> None:
    ids = add_events(pool, 5)
    with running(run_relay, pool, amqp_url, interval_s=0.1):
        wait_for(lambda: not pending(pool))
    for queue in ("results", "ledger", "strategy"):
        got = take(amqp_url, queue)
        assert [e["event_id"] for e in got] == ids
        assert got[0]["type"] == "trial.finished"


def test_an_event_without_a_queue_counts_as_sent(pool: Pool, amqp_url: str) -> None:
    with pool.connection() as conn:
        write_outbox(conn, routing_key="trial.queued", team_id=new_team(conn), study_id=None)
    assert relay_all(pool, amqp_url) == (1, 0)
    assert pending(pool) == []


def test_a_missing_queue_keeps_the_event_pending(pool: Pool, amqp_url: str) -> None:
    ids = add_events(pool, 1)
    queues = ("results", "ledger", "strategy")
    with open_channel(amqp_url) as channel:
        for q in queues:
            channel.queue_unbind(q, broker.EXCHANGE, "trial.finished")
    assert relay_all(pool, amqp_url) == (0, 1)
    assert pending(pool) == ids
    call_api("POST", "/api/definitions", DEFINITIONS.read_bytes())
    assert relay_all(pool, amqp_url) == (1, 0)


def test_relay_survives_a_dropped_connection(
    pool: Pool, amqp_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    def dropped() -> bool:
        # The management API lists a new connection only after a few seconds.
        for c in json.loads(call_api("GET", "/api/connections")):
            with contextlib.suppress(urllib.error.HTTPError):  # already gone
                call_api("DELETE", "/api/connections/" + urllib.parse.quote(c["name"], safe=""))
        return "outbox relay stopped with" in caplog.text

    with running(run_relay, pool, amqp_url, interval_s=0.1):
        first = add_events(pool, 3)
        wait_for(lambda: not pending(pool))
        wait_for(dropped)
        second = add_events(pool, 3)
        wait_for(lambda: not pending(pool))
    assert {e["event_id"] for e in take(amqp_url, "results")} == {*first, *second}


def test_a_duplicate_message_changes_nothing(pool: Pool, amqp_url: str) -> None:
    add_events(pool, 1)
    assert relay_all(pool, amqp_url) == (1, 0)
    with pool.connection() as conn:  # as if the relay died before its commit
        conn.execute("update outbox set published_at = null")
    assert relay_all(pool, amqp_url) == (1, 0)

    events: list[Event] = []

    def handler(conn: Connection[DictRow], event: Event) -> None:
        events.append(event)
        rename(conn, event)

    with running(run_consumer, pool, amqp_url, "results", handler):
        wait_for(lambda: len(events) == 1)
        time.sleep(1)  # time for the second copy to arrive
    assert len(events) == 1
    assert renames(pool, events[0]) == 1
    assert take(amqp_url, "results") == []
    assert take(amqp_url, "results.dead") == []


def test_a_failing_or_unreadable_message_is_dead_lettered(pool: Pool, amqp_url: str) -> None:
    ids = add_events(pool, 1)
    assert relay_all(pool, amqp_url) == (1, 0)
    marker = str(uuid.uuid4())
    with open_channel(amqp_url) as channel:
        channel.basic_publish("", "results", json.dumps({"junk": marker}).encode())

    def boom(conn: Connection[DictRow], event: Event) -> None:
        raise RuntimeError("boom")

    dead: list[dict[str, Any]] = []

    def both_dead() -> bool:
        dead.extend(take(amqp_url, "results.dead"))
        return len(dead) == 2

    with running(run_consumer, pool, amqp_url, "results", boom):
        wait_for(both_dead)
    assert {e.get("event_id") or e.get("junk") for e in dead} == {ids[0], marker}
