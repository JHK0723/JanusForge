"""A10 and A11 end to end against a real RabbitMQ 4 with the management plugin.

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
import psycopg
import pytest
from fastapi.testclient import TestClient
from pika.adapters.blocking_connection import BlockingChannel
from psycopg import Connection
from psycopg.rows import DictRow, dict_row

from Backend.events import broker
from Backend.events.consumer import (
    ATTEMPT_HEADER,
    ERROR_HEADER,
    RETRY_STEPS,
    RetryStep,
    run_consumer,
)
from Backend.events.consumers import run_consumers
from Backend.events.event import Event
from Backend.events.outbox import write_outbox
from Backend.events.relay import publish_pending, run_relay
from Backend.main import create_app
from Backend.storage import DevArtifactStore
from tests.integration.test_outbox_relay import Pool, add_events, new_team, pending, pool, renames
from tests.integration.test_study_api import SECRET, Member, create, trials_of, worker_for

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


FAST_RETRIES = tuple(RetryStep(step.exchange, 0.2) for step in RETRY_STEPS)


def take_with_headers(url: str, queue: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    with open_channel(url) as channel:
        method, properties, body = channel.basic_get(queue, auto_ack=True)
        if method is None or properties is None or body is None:
            return []
        return [(json.loads(body), properties.headers or {})]


def wait_for_dead(url: str, queue: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    dead: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def arrived() -> bool:
        dead.extend(take_with_headers(url, queue))
        return bool(dead)

    wait_for(arrived)
    return dead


def test_a_message_that_always_fails_is_dead_lettered_after_capped_retries(
    pool: Pool, amqp_url: str
) -> None:
    """The A11 acceptance check."""
    [event_id] = add_events(pool, 1)
    assert relay_all(pool, amqp_url) == (1, 0)
    calls: list[str] = []

    def boom(conn: Connection[DictRow], event: Event) -> None:
        calls.append(str(event.event_id))
        rename(conn, event)
        raise RuntimeError("boom")

    with running(run_consumer, pool, amqp_url, "results", boom, retry_steps=FAST_RETRIES):
        dead = wait_for_dead(amqp_url, "results.dead")
    assert calls == [event_id] * 4  # the first try and three retries
    [(body, headers)] = dead
    assert body["event_id"] == event_id
    assert (headers[ATTEMPT_HEADER], headers[ERROR_HEADER]) == (4, "RuntimeError")
    assert take(amqp_url, "results") == []
    # The other consumers of the same event are not affected by the retries.
    assert [e["event_id"] for e in take(amqp_url, "strategy")] == [event_id]


def test_a_message_that_fails_twice_is_handled_on_the_third_try(pool: Pool, amqp_url: str) -> None:
    add_events(pool, 1)
    assert relay_all(pool, amqp_url) == (1, 0)
    events: list[Event] = []
    done = threading.Event()

    def flaky(conn: Connection[DictRow], event: Event) -> None:
        events.append(event)
        rename(conn, event)
        if len(events) < 3:
            raise RuntimeError("not yet")
        done.set()

    with running(run_consumer, pool, amqp_url, "results", flaky, retry_steps=FAST_RETRIES):
        assert done.wait(20)
    assert renames(pool, events[0]) == 1  # the failed tries left nothing behind
    assert take(amqp_url, "results.dead") == []


def test_an_unreadable_message_goes_straight_to_the_dead_letter_queue(
    pool: Pool, amqp_url: str
) -> None:
    marker = str(uuid.uuid4())
    with open_channel(amqp_url) as channel:
        channel.basic_publish("", "results", json.dumps({"junk": marker}).encode())

    def never(conn: Connection[DictRow], event: Event) -> None:
        raise AssertionError("the handler must not run")

    with running(run_consumer, pool, amqp_url, "results", never):
        dead = wait_for_dead(amqp_url, "results.dead")
    [(body, headers)] = dead
    assert body == {"junk": marker}
    assert headers[ERROR_HEADER] == "BadEventError"


def test_a_study_runs_to_the_end_through_the_broker(
    pool: Pool, amqp_url: str, fresh_db_url: str, tmp_path: Path
) -> None:
    """EVENTS_MODE=rabbitmq: API, relay and consumers service together."""
    app = create_app(
        fresh_db_url,
        store=DevArtifactStore(tmp_path),
        jwt_secret=SECRET,
        events_mode="rabbitmq",
    )
    with (
        psycopg.connect(fresh_db_url, autocommit=True, row_factory=dict_row) as sql,
        TestClient(app) as client,
        running(run_relay, pool, amqp_url, interval_s=0.1),
        running(run_consumers, pool, amqp_url, reap_interval_s=0.2),
    ):
        member = Member(sql)
        study = create(client, member, caps={"max_trials": 10, "max_gpu_hours": 1})
        auth = worker_for(client, sql, member.team_id)

        def claim() -> dict[str, Any] | None:
            r = client.post("/v1/trials/claim?wait=0", json={"slots_free": 1}, headers=auth)
            return r.json() if r.status_code == 200 else None

        # The first worker dies with this trial: the service's reaper must requeue it.
        lost = claim()
        assert lost is not None
        sql.execute(
            "update trials set lease_expires_at = now() - interval '1 second' where id = %s",
            (lost["trial_id"],),
        )

        def study_done() -> bool:
            job = claim()
            if job is not None:
                body = {
                    "attempt": job["attempt"],
                    "status": "FAILED",
                    "error": "x",
                    "gpu_seconds": 0,
                }
                r = client.post(f"/v1/trials/{job['trial_id']}/result", json=body, headers=auth)
                assert r.status_code == 204, r.text
            got = client.get(f"/v1/studies/{study['id']}", headers=member.headers).json()
            return bool(got["status"] == "COMPLETED")

        wait_for(study_done, timeout=40)
        rows = trials_of(sql, study["id"])
        assert len(rows) == 10  # 8 at creation, 2 proposed by the strategy consumer
        assert {r["status"] for r in rows} == {"FAILED"}

        def audited() -> bool:
            row = sql.execute(
                "select count(*) as n from events where study_id = %s", (study["id"],)
            ).fetchone()
            return row is not None and row["n"] == 10

        wait_for(audited)
    assert take(amqp_url, "results.dead") == take(amqp_url, "strategy.dead") == []
