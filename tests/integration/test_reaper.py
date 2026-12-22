"""A9: reap_expired_leases() requeues expired leases and fails trials after the retry limit.

The SQL tests run in a transaction that is rolled back. The end-to-end tests go
through the API: a worker claims, "dies" (its lease is expired by hand), the
reaper requeues the trial and a second worker finishes it, while the first
worker is fenced off.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import errors
from psycopg.rows import dict_row

from Backend.api.worker_api import make_pool
from Backend.events.outbox import write_outbox
from Backend.events.reaper import reap_and_handle, reap_once
from Backend.main import create_app
from Backend.storage import DevArtifactStore
from Backend.studies.proposals import QUEUE_DEPTH
from tests.integration.test_claim import claim, make_study, make_team, make_trial, make_worker
from tests.integration.test_study_api import (
    SECRET,
    Member,
    create,
    trials_of,
    worker_for,
)

# --- helpers -------------------------------------------------------------------------


def expire(conn: psycopg.Connection[Any], trial_id: uuid.UUID, seconds_ago: int = 5) -> None:
    """Pretend the worker died: its lease ran out ``seconds_ago`` seconds ago."""
    conn.execute(
        "update trials set lease_expires_at = now() - make_interval(secs => %s) where id = %s",
        (seconds_ago, trial_id),
    )


def reap(conn: psycopg.Connection[Any], limit: int = 500) -> list[dict[str, Any]]:
    cur = conn.execute("select * from reap_expired_leases(%s)", (limit,))
    assert cur.description is not None
    names = [c.name for c in cur.description]
    return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]


def trial(conn: psycopg.Connection[Any], trial_id: uuid.UUID) -> dict[str, Any]:
    cur = conn.execute("select * from trials where id = %s", (trial_id,))
    assert cur.description is not None
    row = cur.fetchone()
    assert row is not None
    return dict(zip([c.name for c in cur.description], row, strict=True))


def events_for(conn: psycopg.Connection[Any], trial_id: uuid.UUID) -> list[tuple[str, Any]]:
    rows = conn.execute(
        "select routing_key, envelope from outbox where envelope->>'trial_id' = %s order by id",
        (str(trial_id),),
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def running_trial(
    conn: psycopg.Connection[Any], *, max_attempts: int = 3
) -> tuple[uuid.UUID, uuid.UUID]:
    """A claimed trial and its worker, in a team of its own."""
    team = make_team(conn)
    study = make_study(conn, team)
    trial_id = make_trial(conn, team, study, max_attempts=max_attempts)
    worker = make_worker(conn, team)
    claimed = claim(conn, worker)
    assert claimed is not None and claimed["id"] == trial_id
    return trial_id, worker


# --- the SQL function ----------------------------------------------------------------


def test_an_expired_lease_goes_back_to_the_queue(db: psycopg.Connection[Any]) -> None:
    trial_id, worker = running_trial(db)
    before = trial(db, trial_id)
    expire(db, trial_id)

    reaped = reap(db)

    assert [(r["trial_id"], r["attempt"], r["outcome"]) for r in reaped] == [
        (trial_id, 1, "requeued")
    ]
    after = trial(db, trial_id)
    assert after["status"] == "QUEUED"
    assert after["worker_id"] is None
    assert after["lease_expires_at"] is None
    assert after["attempt"] == 1  # the next claim makes it 2
    assert after["queued_at"] == before["queued_at"]  # keeps its place in the queue
    assert after["started_at"] == before["started_at"]
    assert after["finished_at"] is None

    [(key, env)] = events_for(db, trial_id)
    assert key == "trial.queued"
    assert env["type"] == "trial.queued"
    assert env["attempt"] == 1
    assert env["payload"] == {"reason": "lease_expired", "worker_id": str(worker)}


def test_the_next_claim_raises_the_fencing_token(db: psycopg.Connection[Any]) -> None:
    trial_id, _ = running_trial(db)
    expire(db, trial_id)
    reap(db)
    team = trial(db, trial_id)["team_id"]

    again = claim(db, make_worker(db, team))

    assert again is not None
    assert (again["id"], again["attempt"], again["status"]) == (trial_id, 2, "RUNNING")


def test_the_last_attempt_fails_the_trial(db: psycopg.Connection[Any]) -> None:
    trial_id, worker = running_trial(db, max_attempts=1)
    expire(db, trial_id)

    [reaped] = reap(db)

    assert reaped["outcome"] == "failed"
    after = trial(db, trial_id)
    assert after["status"] == "FAILED"
    assert after["lease_expires_at"] is None
    assert after["finished_at"] is not None
    assert after["worker_id"] == worker  # kept: the worker that held the last attempt
    assert after["error"] == "lease expired on attempt 1 of 1; no attempts left"

    [(key, env)] = events_for(db, trial_id)
    assert key == "trial.finished"
    assert env["payload"] == {
        "status": "FAILED",
        "metric": None,
        "gpu_seconds": 0,
        "worker_id": str(worker),
        "reason": "lease_expired",
    }


def test_retries_until_the_limit_then_fails(db: psycopg.Connection[Any]) -> None:
    trial_id, _ = running_trial(db, max_attempts=3)
    team = trial(db, trial_id)["team_id"]
    outcomes = []
    for attempt in (1, 2, 3):
        if attempt > 1:
            claimed = claim(db, make_worker(db, team))
            assert claimed is not None and claimed["attempt"] == attempt
        expire(db, trial_id)
        outcomes += [r["outcome"] for r in reap(db)]
    assert outcomes == ["requeued", "requeued", "failed"]
    assert trial(db, trial_id)["status"] == "FAILED"
    assert [k for k, _ in events_for(db, trial_id)] == [
        "trial.queued",
        "trial.queued",
        "trial.finished",
    ]


def test_live_leases_and_other_states_are_left_alone(db: psycopg.Connection[Any]) -> None:
    live, _ = running_trial(db)
    team = make_team(db)
    study = make_study(db, team)
    queued = make_trial(db, team, study)
    done = make_trial(db, team, study)
    db.execute("update trials set status = 'SUCCEEDED', finished_at = now() where id = %s", (done,))

    assert reap(db) == []
    assert trial(db, live)["status"] == "RUNNING"
    assert trial(db, queued)["status"] == "QUEUED"
    assert trial(db, done)["status"] == "SUCCEEDED"
    assert events_for(db, live) == []


def test_the_limit_takes_the_oldest_expiry_first(db: psycopg.Connection[Any]) -> None:
    trials = [running_trial(db)[0] for _ in range(3)]
    for seconds_ago, trial_id in zip((30, 10, 20), trials, strict=True):
        expire(db, trial_id, seconds_ago)

    first = reap(db, limit=2)
    rest = reap(db, limit=2)

    assert [r["trial_id"] for r in first] == [trials[0], trials[2]]
    assert [r["trial_id"] for r in rest] == [trials[1]]
    assert reap(db) == []


@pytest.mark.parametrize("limit", [0, -1, 10_001])
def test_rejects_a_bad_limit(db: psycopg.Connection[Any], limit: int) -> None:
    with pytest.raises(errors.InvalidParameterValue):
        reap(db, limit)


def test_envelope_matches_the_python_outbox_writer(db: psycopg.Connection[Any]) -> None:
    trial_id, _ = running_trial(db)
    row = trial(db, trial_id)
    expire(db, trial_id)
    reap(db)
    write_outbox(
        db,
        routing_key="trial.queued",
        team_id=row["team_id"],
        study_id=row["study_id"],
        trial_id=trial_id,
        attempt=1,
    )
    (_, from_sql), (_, from_python) = events_for(db, trial_id)
    assert set(from_sql) == set(from_python)
    for key in ("type", "team_id", "study_id", "trial_id", "attempt", "request_id"):
        assert from_sql[key] == from_python[key], key
    # Both write a UTC ISO 8601 time with an explicit offset.
    assert from_sql["occurred_at"].endswith("+00:00")
    assert from_python["occurred_at"].endswith("+00:00")


def test_concurrent_reapers_reap_each_trial_once(fresh_db_url: str) -> None:
    with psycopg.connect(fresh_db_url, autocommit=True) as conn:
        trial_ids = []
        for _ in range(40):
            trial_id, _ = running_trial(conn)
            expire(conn, trial_id)
            trial_ids.append(trial_id)

    seen: Counter[uuid.UUID] = Counter()
    lock = threading.Lock()
    start = threading.Barrier(4)

    def run() -> None:
        with psycopg.connect(fresh_db_url) as conn:
            start.wait()
            rows = reap(conn, limit=7)
            while rows:
                conn.commit()
                with lock:
                    seen.update(r["trial_id"] for r in rows)
                rows = reap(conn, limit=7)
            conn.commit()

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert {t: seen[t] for t in trial_ids} == dict.fromkeys(trial_ids, 1)
    with psycopg.connect(fresh_db_url) as conn:
        rows = conn.execute(
            "select envelope->>'trial_id', count(*) from outbox "
            "where routing_key = 'trial.queued' and envelope->>'trial_id' = any(%s) "
            "group by 1",
            ([str(t) for t in trial_ids],),
        ).fetchall()
    assert len(rows) == len(trial_ids) and {n for _, n in rows} == {1}


# --- end to end, through the API -----------------------------------------------------


@pytest.fixture(scope="module")
def sql(fresh_db_url: str) -> Any:
    with psycopg.connect(fresh_db_url, autocommit=True, row_factory=dict_row) as conn:
        yield conn


def build(url: str, tmp: Path, **kwargs: Any) -> TestClient:
    app = create_app(
        url,
        store=DevArtifactStore(tmp),
        claim_poll_seconds=0.05,
        jwt_secret=SECRET,
        **kwargs,
    )
    return TestClient(app)


def wait_for(predicate: Any, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


def test_a_dead_workers_trial_is_requeued_and_finished_elsewhere(
    fresh_db_url: str, sql: Any, tmp_path: Path
) -> None:
    """The A9 acceptance check: kill a lease and see the requeue."""
    with build(fresh_db_url, tmp_path, reaper_interval_seconds=0.1) as client:
        member = Member(sql)
        study = create(client, member, caps={"max_trials": 1, "max_gpu_hours": 1})
        first = worker_for(client, sql, member.team_id)
        second = worker_for(client, sql, member.team_id)

        a = client.post("/v1/trials/claim?wait=0", json={"slots_free": 1}, headers=first).json()
        assert a["attempt"] == 1
        sql.execute(
            "update trials set lease_expires_at = now() - interval '1 second' where id = %s",
            (a["trial_id"],),
        )  # the first worker dies

        wait_for(lambda: trials_of(sql, study["id"])[0]["status"] == "QUEUED")

        b = client.post("/v1/trials/claim?wait=0", json={"slots_free": 1}, headers=second).json()
        assert (b["trial_id"], b["attempt"]) == (a["trial_id"], 2)

        # The first worker wakes up: every call about its attempt is fenced off.
        late = client.post(
            f"/v1/trials/{a['trial_id']}/heartbeat", json={"attempt": 1}, headers=first
        )
        assert late.status_code == 409
        assert late.json()["error"]["code"] in ("stale_attempt", "lease_lost")
        stale = client.post(
            f"/v1/trials/{a['trial_id']}/result",
            json={"attempt": 1, "status": "FAILED", "error": "x", "gpu_seconds": 0},
            headers=first,
        )
        assert stale.status_code == 409

        done = client.post(
            f"/v1/trials/{b['trial_id']}/result",
            json={"attempt": 2, "status": "FAILED", "error": "boom", "gpu_seconds": 0},
            headers=second,
        )
        assert done.status_code == 204, done.text
        final = client.get(f"/v1/studies/{study['id']}", headers=member.headers).json()
        assert final["status"] == "COMPLETED"


def test_a_trial_out_of_attempts_lets_the_strategy_replace_it(
    fresh_db_url: str, sql: Any, tmp_path: Path
) -> None:
    with build(fresh_db_url, tmp_path, reaper_interval_seconds=None) as client:
        member = Member(sql)
        study = create(client, member, caps={"max_trials": 20, "max_gpu_hours": 1})
        auth = worker_for(client, sql, member.team_id)
        a = client.post("/v1/trials/claim?wait=0", json={"slots_free": 1}, headers=auth).json()
        sql.execute(
            "update trials set max_attempts = 1, lease_expires_at = now() - interval '1 second' "
            "where id = %s",
            (a["trial_id"],),
        )

        pool = make_pool(fresh_db_url)
        pool.open()
        try:
            # The reaper sweeps the whole database, so count at least our trial.
            assert reap_and_handle(pool, inline_events=True) >= 1
            assert reap_once(pool) == []  # nothing left: running it again changes nothing
        finally:
            pool.close()

        rows = trials_of(sql, study["id"])
        assert [r["status"] for r in rows].count("FAILED") == 1
        assert len(rows) == QUEUE_DEPTH + 1  # the strategy proposed a replacement
        assert sum(1 for r in rows if r["status"] == "QUEUED") == QUEUE_DEPTH


def test_the_app_reaps_on_startup_and_stops_cleanly(
    fresh_db_url: str, sql: Any, tmp_path: Path
) -> None:
    member = Member(sql)
    with build(fresh_db_url, tmp_path, reaper_interval_seconds=None) as client:
        study = create(client, member, caps={"max_trials": 5, "max_gpu_hours": 1})
        auth = worker_for(client, sql, member.team_id)
        a = client.post("/v1/trials/claim?wait=0", json={"slots_free": 1}, headers=auth).json()
    sql.execute(
        "update trials set lease_expires_at = now() - interval '1 second' where id = %s",
        (a["trial_id"],),
    )
    # A new app instance with the default interval reaps at startup.
    with build(fresh_db_url, tmp_path):
        wait_for(
            lambda: (
                next(r for r in trials_of(sql, study["id"]) if str(r["id"]) == a["trial_id"])[
                    "status"
                ]
                == "QUEUED"
            )
        )
