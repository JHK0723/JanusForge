"""A7: claim_trial() hands out each trial once, oldest first, only where it fits.

Every test makes its own team, and claims only ever see the worker's team, so
tests in this module do not see each other's trials even when they commit.
"""

from __future__ import annotations

import json
import threading
import uuid
from collections import Counter
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from psycopg import errors

LEASE_SECONDS = 60


# --- helpers -------------------------------------------------------------------------


def _one(conn: psycopg.Connection, query: str, *params: Any) -> Any:
    row = conn.execute(query.encode(), params).fetchone()
    assert row is not None
    return row[0]


def make_team(conn: psycopg.Connection) -> uuid.UUID:
    team_id: uuid.UUID = _one(conn, "insert into teams (name) values ('lab') returning id")
    return team_id


def make_study(conn: psycopg.Connection, team_id: uuid.UUID, status: str = "ACTIVE") -> uuid.UUID:
    study_id: uuid.UUID = _one(
        conn,
        "insert into studies (team_id, created_by, name, status, stop_reason, code_ref, "
        "dataset_ref, direction, search_space, strategy_type, max_trials, max_gpu_hours, "
        "image, limits) values (%s, %s, 'sweep', %s, %s, %s, %s, 'maximize', %s, 'random', "
        "10, 1, 'janusforge/python-cpu:3.12', %s) returning id",
        team_id,
        uuid.uuid4(),
        status,
        "max_trials" if status == "STOPPED_AT_CAP" else None,
        json.dumps({"kind": "storage", "path": "studies/s1/code.zip"}),
        json.dumps({"kind": "url", "url": "https://example.com/d.csv"}),
        json.dumps({"lr": {"type": "float", "low": 0.001, "high": 0.1}}),
        json.dumps({"cpus": 2, "memory_gb": 4, "timeout_s": 600}),
    )
    return study_id


def make_trial(
    conn: psycopg.Connection,
    team_id: uuid.UUID,
    study_id: uuid.UUID,
    *,
    queued_offset_s: int = 0,
    min_ram_gb: float = 0,
    min_vram_gb: float = 0,
    requires_gpu: bool = False,
    attempt: int = 0,
    max_attempts: int = 3,
) -> uuid.UUID:
    trial_id: uuid.UUID = _one(
        conn,
        "insert into trials (team_id, study_id, params, seed, queued_at, min_ram_gb, "
        "min_vram_gb, requires_gpu, attempt, max_attempts) "
        "values (%s, %s, '{}', 1, now() + %s, %s, %s, %s, %s, %s) returning id",
        team_id,
        study_id,
        timedelta(seconds=queued_offset_s),
        min_ram_gb,
        min_vram_gb,
        requires_gpu,
        attempt,
        max_attempts,
    )
    return trial_id


def make_worker(
    conn: psycopg.Connection,
    team_id: uuid.UUID,
    *,
    ram_gb: float = 8,
    max_vram_gb: float = 0,
    gpu_count: int = 0,
    revoked: bool = False,
) -> uuid.UUID:
    worker_id: uuid.UUID = _one(
        conn,
        "insert into workers (team_id, name, hardware, slots, cpu_cores, ram_gb, max_vram_gb, "
        "gpu_count, token_hash, revoked_at) "
        "values (%s, 'box', '{}', 1, 4, %s, %s, %s, %s, case when %s then now() end) "
        "returning id",
        team_id,
        ram_gb,
        max_vram_gb,
        gpu_count,
        uuid.uuid4().hex,
        revoked,
    )
    return worker_id


def claim(
    conn: psycopg.Connection, worker_id: uuid.UUID, lease_seconds: int = LEASE_SECONDS
) -> dict[str, Any] | None:
    cur = conn.execute("select * from claim_trial(%s, %s)", (worker_id, lease_seconds))
    rows = cur.fetchall()
    assert len(rows) <= 1, "claim_trial must return at most one row"
    if not rows:
        return None
    assert cur.description is not None
    return dict(zip([c.name for c in cur.description], rows[0], strict=True))


# --- behaviour -----------------------------------------------------------------------


def test_claim_sets_running_worker_attempt_and_lease(db: psycopg.Connection) -> None:
    team = make_team(db)
    trial = make_trial(db, team, make_study(db, team))
    worker = make_worker(db, team)

    got = claim(db, worker)

    assert got is not None
    assert got["id"] == trial
    assert got["status"] == "RUNNING"
    assert got["worker_id"] == worker
    assert got["attempt"] == 1
    assert got["started_at"] is not None
    now = _one(db, "select now()")
    assert got["lease_expires_at"] == now + timedelta(seconds=LEASE_SECONDS)


def test_claim_returns_nothing_when_queue_is_empty(db: psycopg.Connection) -> None:
    team = make_team(db)
    assert claim(db, make_worker(db, team)) is None


def test_claim_takes_oldest_queued_trial_first(db: psycopg.Connection) -> None:
    team = make_team(db)
    study = make_study(db, team)
    newer = make_trial(db, team, study, queued_offset_s=0)
    older = make_trial(db, team, study, queued_offset_s=-30)
    worker = make_worker(db, team)

    first, second = claim(db, worker), claim(db, worker)

    assert first is not None and first["id"] == older
    assert second is not None and second["id"] == newer
    assert claim(db, worker) is None


def test_claim_never_crosses_teams(db: psycopg.Connection) -> None:
    mine, theirs = make_team(db), make_team(db)
    make_trial(db, theirs, make_study(db, theirs))
    assert claim(db, make_worker(db, mine)) is None


@pytest.mark.parametrize(
    ("trial_req", "worker_hw", "fits"),
    [
        ({"requires_gpu": True}, {}, False),
        ({"requires_gpu": True}, {"gpu_count": 1, "max_vram_gb": 8}, True),
        ({"min_vram_gb": 12}, {"gpu_count": 1, "max_vram_gb": 8}, False),
        ({"min_vram_gb": 8}, {"gpu_count": 1, "max_vram_gb": 8}, True),
        ({"min_ram_gb": 16}, {"ram_gb": 8}, False),
        ({"min_ram_gb": 8}, {"ram_gb": 8}, True),
    ],
)
def test_claim_matches_requirements(
    db: psycopg.Connection,
    trial_req: dict[str, Any],
    worker_hw: dict[str, Any],
    fits: bool,
) -> None:
    team = make_team(db)
    make_trial(db, team, make_study(db, team), **trial_req)
    got = claim(db, make_worker(db, team, **worker_hw))
    assert (got is not None) is fits


def test_claim_skips_what_does_not_fit_and_takes_what_does(db: psycopg.Connection) -> None:
    team = make_team(db)
    study = make_study(db, team)
    make_trial(db, team, study, queued_offset_s=-60, requires_gpu=True)
    cpu_trial = make_trial(db, team, study, queued_offset_s=0)

    got = claim(db, make_worker(db, team))

    assert got is not None and got["id"] == cpu_trial


@pytest.mark.parametrize("status", ["STOPPED_AT_CAP", "COMPLETED", "CANCELLED", "FAILED"])
def test_claim_skips_trials_of_inactive_studies(db: psycopg.Connection, status: str) -> None:
    team = make_team(db)
    make_trial(db, team, make_study(db, team, status=status))
    assert claim(db, make_worker(db, team)) is None


def test_claim_skips_trials_with_no_attempt_left(db: psycopg.Connection) -> None:
    team = make_team(db)
    make_trial(db, team, make_study(db, team), attempt=3, max_attempts=3)
    assert claim(db, make_worker(db, team)) is None


def test_claim_skips_trials_that_are_not_queued(db: psycopg.Connection) -> None:
    team = make_team(db)
    trial = make_trial(db, team, make_study(db, team))
    db.execute("update trials set status = 'CANCELLED' where id = %s", (trial,))
    assert claim(db, make_worker(db, team)) is None


def test_revoked_or_unknown_worker_gets_nothing(db: psycopg.Connection) -> None:
    team = make_team(db)
    make_trial(db, team, make_study(db, team))
    assert claim(db, make_worker(db, team, revoked=True)) is None
    assert claim(db, uuid.uuid4()) is None


def test_reclaim_after_requeue_increments_attempt(db: psycopg.Connection) -> None:
    team = make_team(db)
    trial = make_trial(db, team, make_study(db, team))
    worker = make_worker(db, team)
    first = claim(db, worker)
    assert first is not None and first["attempt"] == 1

    # What the reaper (A9) will do when the lease expires.
    db.execute(
        "update trials set status = 'QUEUED', worker_id = null, lease_expires_at = null "
        "where id = %s",
        (trial,),
    )
    second = claim(db, worker)

    assert second is not None and second["id"] == trial and second["attempt"] == 2


def test_reclaim_keeps_the_first_start_time(db: psycopg.Connection) -> None:
    team = make_team(db)
    trial = make_trial(db, team, make_study(db, team))
    worker = make_worker(db, team)
    assert claim(db, worker) is not None
    # now() is fixed inside this test's transaction, so move the first start
    # into the past; otherwise overwriting it would look the same.
    first_start = _one(
        db,
        "update trials set started_at = now() - interval '10 minutes' where id = %s "
        "returning started_at",
        trial,
    )
    db.execute(
        "update trials set status = 'QUEUED', worker_id = null, lease_expires_at = null "
        "where id = %s",
        (trial,),
    )

    second = claim(db, worker)

    assert second is not None and second["attempt"] == 2
    assert second["started_at"] == first_start


@pytest.mark.parametrize("lease_seconds", [0, -5, 3601])
def test_claim_rejects_bad_lease_length(db: psycopg.Connection, lease_seconds: int) -> None:
    team = make_team(db)
    with pytest.raises(errors.InvalidParameterValue):
        claim(db, make_worker(db, team), lease_seconds=lease_seconds)


# --- concurrency (committed data, one connection per thread) --------------------------


def _seed_committed(
    url: str, n_trials: int, n_workers: int
) -> tuple[uuid.UUID, list[uuid.UUID], list[uuid.UUID]]:
    with psycopg.connect(url, autocommit=True) as conn:
        team = make_team(conn)
        study = make_study(conn, team)
        trials = [make_trial(conn, team, study) for _ in range(n_trials)]
        workers = [make_worker(conn, team) for _ in range(n_workers)]
    return team, trials, workers


def test_parallel_claims_never_hand_out_a_trial_twice(fresh_db_url: str) -> None:
    n_trials, n_workers = 300, 24
    _, trials, workers = _seed_committed(fresh_db_url, n_trials, n_workers)
    claimed: list[uuid.UUID] = []
    lock = threading.Lock()
    failures: list[BaseException] = []
    start = threading.Barrier(n_workers)

    def run(worker_id: uuid.UUID) -> None:
        try:
            with psycopg.connect(fresh_db_url, autocommit=True) as conn:
                start.wait()
                while (got := claim(conn, worker_id)) is not None:
                    with lock:
                        claimed.append(got["id"])
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=run, args=(w,)) for w in workers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)

    assert not failures, failures
    duplicates = [tid for tid, n in Counter(claimed).items() if n > 1]
    assert duplicates == []
    assert sorted(claimed) == sorted(trials)
    with psycopg.connect(fresh_db_url) as conn:
        rows = conn.execute(
            "select status, attempt, count(*) from trials where id = any(%s) "
            "group by status, attempt",
            (trials,),
        ).fetchall()
    assert rows == [("RUNNING", 1, n_trials)]


def test_simultaneous_claims_on_a_short_queue_get_distinct_trials(fresh_db_url: str) -> None:
    n_trials, n_workers = 5, 20
    _, trials, workers = _seed_committed(fresh_db_url, n_trials, n_workers)
    results: list[uuid.UUID | None] = []
    lock = threading.Lock()
    start = threading.Barrier(n_workers)

    def run(worker_id: uuid.UUID) -> None:
        with psycopg.connect(fresh_db_url, autocommit=True) as conn:
            start.wait()
            got = claim(conn, worker_id)
            with lock:
                results.append(None if got is None else got["id"])

    threads = [threading.Thread(target=run, args=(w,)) for w in workers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    won = [r for r in results if r is not None]
    assert len(results) == n_workers
    assert sorted(won) == sorted(trials)  # each trial exactly once, nobody blocked forever
    assert results.count(None) == n_workers - n_trials
