"""A11 with EVENTS_MODE=inline: the API runs the same handlers from the outbox."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import Connection
from psycopg.rows import DictRow, dict_row

from Backend.events import inline
from Backend.events.event import Event
from Backend.events.handlers import HANDLERS, record_event
from Backend.events.inline import MAX_ATTEMPTS, dispatch_event, dispatch_pending
from Backend.main import create_app
from Backend.storage import DevArtifactStore
from tests.integration.test_outbox_relay import Pool, add_events, pending, pool
from tests.integration.test_study_api import SECRET, Member, create, trials_of, worker_for

__all__ = ["pool"]  # the fixture


@pytest.fixture
def client(fresh_db_url: str, tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(
        fresh_db_url,
        store=DevArtifactStore(tmp_path),
        jwt_secret=SECRET,
        events_mode="inline",
        reaper_interval_seconds=None,
    )
    with TestClient(app) as c:
        yield c


@pytest.fixture
def sql(fresh_db_url: str) -> Iterator[psycopg.Connection[Any]]:
    with psycopg.connect(fresh_db_url, autocommit=True, row_factory=dict_row) as conn:
        yield conn


def outbox_row(sql: psycopg.Connection[Any], event_id: str) -> Any:
    return sql.execute("select * from outbox where event_id = %s", (event_id,)).fetchone()


def use_handlers(monkeypatch: pytest.MonkeyPatch, **handlers: Any) -> None:
    monkeypatch.setattr(inline, "HANDLERS", {"trial.finished": handlers})


def report_one(client: TestClient, sql: Any, member: Member) -> dict[str, Any]:
    auth = worker_for(client, sql, member.team_id)
    job = client.post("/v1/trials/claim?wait=0", json={"slots_free": 1}, headers=auth).json()
    r = client.post(
        f"/v1/trials/{job['trial_id']}/result",
        json={"attempt": 1, "status": "FAILED", "error": "x", "gpu_seconds": 2},
        headers=auth,
    )
    assert r.status_code == 204, r.text
    return dict(job)


def test_a_result_is_audited_and_the_strategy_proposes_the_next_trial(
    client: TestClient, sql: Any, pool: Pool
) -> None:
    member = Member(sql)
    study = create(client, member, caps={"max_trials": 20, "max_gpu_hours": 1})
    job = report_one(client, sql, member)

    assert len(trials_of(sql, study["id"])) == 9
    [audit] = sql.execute("select * from events where trial_id = %s", (job["trial_id"],)).fetchall()
    assert (audit["type"], audit["attempt"]) == ("trial.finished", 1)
    assert audit["worker_id"] is not None
    assert audit["payload"]["status"] == "FAILED"
    row = outbox_row(sql, audit["event_id"])
    assert row["published_at"] is not None
    assert audit["occurred_at"] == datetime.fromisoformat(row["envelope"]["occurred_at"])


def test_the_timer_handles_an_event_its_api_process_never_did(
    client: TestClient, sql: Any, pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = Member(sql)
    study = create(client, member, caps={"max_trials": 20, "max_gpu_hours": 1})
    # The process "dies" between the commit and the handlers.
    monkeypatch.setattr("Backend.api.worker_api.dispatch_after_commit", lambda *_: None)
    report_one(client, sql, member)
    assert len(trials_of(sql, study["id"])) == 8

    dispatch_pending(pool)
    assert len(trials_of(sql, study["id"])) == 9
    dispatch_pending(pool)  # the new trial's own trial.queued event
    assert pending(pool) == []
    assert dispatch_pending(pool) == 0
    assert len(trials_of(sql, study["id"])) == 9


def test_a_failed_handler_is_retried_without_repeating_the_others(
    pool: Pool, sql: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    [event_id] = add_events(pool, 1)
    calls: list[str] = []

    def good(conn: Connection[DictRow], event: Event) -> None:
        calls.append("good")
        record_event(conn, event)

    def flaky(conn: Connection[DictRow], event: Event) -> None:
        calls.append("flaky")
        if calls.count("flaky") == 1:
            conn.execute("select 1/0")  # also breaks its own savepoint

    use_handlers(monkeypatch, flaky=flaky, good=good)
    assert dispatch_pending(pool) == 0
    row = outbox_row(sql, event_id)
    assert (row["published_at"], row["last_error"]) == (None, "flaky: DivisionByZero")
    assert dispatch_pending(pool) == 1
    assert calls == ["flaky", "good", "flaky"]
    row = outbox_row(sql, event_id)
    assert row["published_at"] is not None and row["last_error"] is None


def test_an_event_that_always_fails_is_given_up_on(
    pool: Pool, sql: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    [bad, good] = add_events(pool, 2)
    calls: list[str] = []

    def handler(conn: Connection[DictRow], event: Event) -> None:
        calls.append(str(event.event_id))
        if str(event.event_id) == bad:
            raise RuntimeError("boom")

    use_handlers(monkeypatch, results=handler)
    for _ in range(MAX_ATTEMPTS + 3):
        dispatch_pending(pool)
    assert calls.count(bad) == MAX_ATTEMPTS
    assert calls.count(good) == 1  # not held up by the bad one
    row = outbox_row(sql, bad)
    assert row["published_at"] is None  # still visible as pending, with its error
    assert row["last_error"] == "results: RuntimeError"


def test_a_database_error_does_not_use_up_an_attempt(
    pool: Pool, sql: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    [event_id] = add_events(pool, 1)

    def outage(conn: Connection[DictRow], event: Event) -> None:
        raise psycopg.OperationalError("gone")

    use_handlers(monkeypatch, results=outage)
    with pytest.raises(psycopg.OperationalError):
        dispatch_event(pool, uuid.UUID(event_id))
    assert outbox_row(sql, event_id)["publish_attempts"] == 0


def test_dispatchers_at_the_same_time_handle_each_event_once(
    pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = add_events(pool, 20)
    calls: list[str] = []
    use_handlers(monkeypatch, results=lambda conn, event: calls.append(str(event.event_id)))
    start = threading.Barrier(4)

    def run() -> None:
        start.wait()
        dispatch_pending(pool)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(calls) == sorted(ids)
    assert pending(pool) == []


def test_every_consumer_has_a_handler_for_trial_finished() -> None:
    assert set(HANDLERS["trial.finished"]) == {"results", "strategy"}  # ledger: A16
