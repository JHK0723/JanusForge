"""A10 against Postgres only: relay bookkeeping and once-only handling.

The channel here is a stand-in that records messages or fails on purpose;
test_broker.py runs the same code against a real RabbitMQ.
"""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Iterator
from typing import Any, cast

import psycopg
import pytest
from pika.adapters.blocking_connection import BlockingChannel
from pika.exceptions import AMQPConnectionError, UnroutableError
from psycopg import Connection
from psycopg.rows import DictRow
from psycopg_pool import ConnectionPool

from Backend.api.worker_api import make_pool
from Backend.events.consumer import Event, parse_event, process_once
from Backend.events.outbox import write_outbox
from Backend.events.relay import publish_pending

Pool = ConnectionPool[Connection[DictRow]]


class FakeChannel:
    """Confirms every message except the event ids in ``refuse`` and ``drop_on``."""

    def __init__(self, refuse: set[str] | None = None, drop_on: str | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.refuse = refuse or set()
        self.drop_on = drop_on

    def basic_publish(self, *, body: bytes, properties: Any, **_: Any) -> None:
        if properties.message_id == self.drop_on:
            raise AMQPConnectionError("connection lost")
        if properties.message_id in self.refuse:
            raise UnroutableError([])
        self.sent.append(json.loads(body))

    @property
    def ids(self) -> list[str]:
        return [e["event_id"] for e in self.sent]


def as_channel(fake: FakeChannel) -> BlockingChannel:
    return cast(BlockingChannel, fake)


@pytest.fixture
def pool(fresh_db_url: str) -> Iterator[Pool]:
    with make_pool(fresh_db_url) as p:
        with p.connection() as conn:
            conn.execute("truncate outbox, event_receipts")
        yield p


def new_team(conn: Connection[DictRow]) -> uuid.UUID:
    row = conn.execute("insert into teams (name) values ('lab') returning id").fetchone()
    assert row is not None
    team: uuid.UUID = row["id"]
    return team


def add_events(pool: Pool, n: int) -> list[str]:
    with pool.connection() as conn:
        team = new_team(conn)
        return [
            str(write_outbox(conn, routing_key="trial.finished", team_id=team, study_id=None))
            for _ in range(n)
        ]


def publish(pool: Pool, channel: FakeChannel, limit: int = 100) -> tuple[int, int]:
    with pool.connection() as conn:
        return publish_pending(conn, as_channel(channel), limit=limit)


def pending(pool: Pool) -> list[str]:
    with pool.connection() as conn:
        rows = conn.execute(
            "select event_id from outbox where published_at is null order by id"
        ).fetchall()
    return [str(r["event_id"]) for r in rows]


def test_publishes_each_event_once_oldest_first(pool: Pool) -> None:
    ids = add_events(pool, 3)
    channel = FakeChannel()
    assert publish(pool, channel, limit=2) == (2, 0)
    assert publish(pool, channel) == (1, 0)
    assert publish(pool, channel) == (0, 0)
    assert channel.ids == ids
    assert pending(pool) == []


def test_an_event_of_an_open_transaction_is_not_published(pool: Pool) -> None:
    channel = FakeChannel()
    with pool.connection() as conn:
        team = new_team(conn)
        write_outbox(conn, routing_key="trial.finished", team_id=team, study_id=None)
        assert publish(pool, channel) == (0, 0)
    assert publish(pool, channel) == (1, 0)


def test_a_lost_connection_keeps_unconfirmed_events_pending(pool: Pool) -> None:
    ids = add_events(pool, 3)
    with pytest.raises(AMQPConnectionError):
        publish(pool, FakeChannel(drop_on=ids[1]))
    assert pending(pool) == ids[1:]  # the first was confirmed
    channel = FakeChannel()
    publish(pool, channel)
    assert channel.ids == ids[1:]


def test_a_refused_event_stays_pending_and_does_not_block_the_rest(pool: Pool) -> None:
    ids = add_events(pool, 3)
    channel = FakeChannel(refuse={ids[0]})
    assert publish(pool, channel, limit=1) == (0, 1)
    assert publish(pool, channel, limit=1) == (1, 0)
    assert channel.ids == [ids[1]]
    with pool.connection() as conn:
        row = conn.execute("select * from outbox where event_id = %s", (ids[0],)).fetchone()
    assert row is not None
    assert (row["publish_attempts"], row["last_error"]) == (1, "UnroutableError")
    channel.refuse.clear()
    publish(pool, channel)
    assert pending(pool) == []


def test_two_relays_never_publish_the_same_event(pool: Pool) -> None:
    ids = add_events(pool, 40)
    channels = [FakeChannel() for _ in range(4)]
    start = threading.Barrier(4)

    def relay(channel: FakeChannel) -> None:
        start.wait()
        while publish(pool, channel, limit=5)[0]:
            pass

    threads = [threading.Thread(target=relay, args=(c,)) for c in channels]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(i for c in channels for i in c.ids) == sorted(ids)
    assert pending(pool) == []


# --- once-only handling --------------------------------------------------------------


def make_event(pool: Pool) -> Event:
    add_events(pool, 1)
    with pool.connection() as conn:
        row = conn.execute("select envelope from outbox order by id desc limit 1").fetchone()
    assert row is not None
    return parse_event(json.dumps(row["envelope"]).encode())


def rename_team(conn: Connection[DictRow], event: Event) -> None:
    conn.execute("update teams set name = name || '+' where id = %s", (event.team_id,))


def renames(pool: Pool, event: Event) -> int:
    with pool.connection() as conn:
        row = conn.execute("select name from teams where id = %s", (event.team_id,)).fetchone()
    assert row is not None
    return str(row["name"]).count("+")


def test_a_redelivered_event_is_handled_once_per_consumer(pool: Pool) -> None:
    event = make_event(pool)
    assert process_once(pool, "results", event, rename_team) is True
    assert process_once(pool, "results", event, rename_team) is False
    assert renames(pool, event) == 1
    assert process_once(pool, "ledger", event, rename_team) is True


def test_a_failed_handler_leaves_no_trace_and_can_run_again(pool: Pool) -> None:
    event = make_event(pool)

    def fails_late(conn: Connection[DictRow], e: Event) -> None:
        rename_team(conn, e)
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        process_once(pool, "results", event, fails_late)
    assert renames(pool, event) == 0
    assert process_once(pool, "results", event, rename_team) is True


def test_simultaneous_deliveries_run_the_handler_once(pool: Pool) -> None:
    event = make_event(pool)
    start = threading.Barrier(5)
    ran: list[bool] = []

    def deliver() -> None:
        start.wait()
        ran.append(process_once(pool, "results", event, rename_team))

    threads = [threading.Thread(target=deliver) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(ran) == [False] * 4 + [True]
    assert renames(pool, event) == 1


def test_receipts_need_a_team(db: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db.execute(
            "insert into event_receipts (consumer, event_id, team_id) values ('results', %s, %s)",
            (uuid.uuid4(), uuid.uuid4()),
        )
