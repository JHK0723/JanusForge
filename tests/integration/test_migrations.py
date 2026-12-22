"""A2: the migrations apply to an empty database and enforce the contract's rules."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import errors

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "supabase" / "migrations"
TABLES = {
    "teams",
    "members",
    "studies",
    "trials",
    "reproductions",
    "workers",
    "outbox",
    "events",
    "usage_ledger",
    "event_receipts",
}


def _one(db: psycopg.Connection, query: str, *params: Any) -> Any:
    row = db.execute(query.encode(), params).fetchone()
    assert row is not None
    return row[0]


def make_team(db: psycopg.Connection) -> uuid.UUID:
    team_id: uuid.UUID = _one(db, "insert into teams (name) values ('lab') returning id")
    return team_id


def make_study(db: psycopg.Connection, team_id: uuid.UUID, **overrides: Any) -> uuid.UUID:
    values: dict[str, Any] = {
        "team_id": team_id,
        "created_by": uuid.uuid4(),
        "name": "sweep",
        "code_ref": json.dumps({"kind": "storage", "path": "studies/s1/code.zip"}),
        "dataset_ref": json.dumps({"kind": "url", "url": "https://example.com/d.csv"}),
        "direction": "maximize",
        "search_space": json.dumps({"lr": {"type": "float", "low": 0.001, "high": 0.1}}),
        "strategy_type": "random",
        "max_trials": 10,
        "max_gpu_hours": 1,
        "image": "janusforge/python-cpu:3.12",
        "limits": json.dumps({"cpus": 2, "memory_gb": 4, "timeout_s": 600}),
    }
    values.update(overrides)
    cols = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    study_id: uuid.UUID = _one(
        db,
        # Column names come from this test's own dict, not from input.
        f"insert into studies ({cols}) values ({marks}) returning id",  # noqa: S608
        *values.values(),
    )
    return study_id


def make_trial(db: psycopg.Connection, team_id: uuid.UUID, study_id: uuid.UUID) -> uuid.UUID:
    trial_id: uuid.UUID = _one(
        db,
        "insert into trials (team_id, study_id, params, seed) "
        "values (%s, %s, '{\"lr\": 0.01}', 1) returning id",
        team_id,
        study_id,
    )
    return trial_id


def make_worker(db: psycopg.Connection, team_id: uuid.UUID) -> uuid.UUID:
    worker_id: uuid.UUID = _one(
        db,
        "insert into workers (team_id, name, hardware, slots, cpu_cores, ram_gb, token_hash) "
        'values (%s, \'box\', \'{"cpu_cores": 4, "ram_gb": 8, "gpus": []}\', 1, 4, 8, %s) '
        "returning id",
        team_id,
        uuid.uuid4().hex,
    )
    return worker_id


# --- shape ----------------------------------------------------------------------


def test_there_is_at_least_one_migration() -> None:
    assert sorted(MIGRATIONS_DIR.glob("*.sql")), "supabase/migrations/ is empty"


def test_every_table_exists(db: psycopg.Connection) -> None:
    rows = db.execute(
        "select table_name from information_schema.tables where table_schema = 'public'"
    ).fetchall()
    assert {r[0] for r in rows} >= TABLES


def test_every_table_except_teams_has_team_id(db: psycopg.Connection) -> None:
    rows = db.execute(
        "select table_name from information_schema.columns "
        "where table_schema = 'public' and column_name = 'team_id'"
    ).fetchall()
    assert {r[0] for r in rows} >= TABLES - {"teams"}


def test_no_credits_or_balances_anywhere(db: psycopg.Connection) -> None:
    rows = db.execute(
        "select table_name, column_name from information_schema.columns "
        "where table_schema = 'public' "
        "and (column_name like '%%credit%%' or column_name like '%%balance%%')"
    ).fetchall()
    assert rows == []


# --- usage ledger ------------------------------------------------------------------


def test_usage_ledger_counts_a_trial_attempt_once(db: psycopg.Connection) -> None:
    team = make_team(db)
    study = make_study(db, team)
    trial = make_trial(db, team, study)
    insert = (
        "insert into usage_ledger (team_id, study_id, trial_id, attempt, reason, amount) "
        "values (%s, %s, %s, 1, 'gpu_seconds', 30)"
    )
    db.execute(insert, (team, study, trial))
    with pytest.raises(errors.UniqueViolation):
        db.execute(insert, (team, study, trial))


def test_usage_ledger_allows_other_attempts_and_reasons(db: psycopg.Connection) -> None:
    team = make_team(db)
    study = make_study(db, team)
    trial = make_trial(db, team, study)
    for attempt, reason in [(1, "gpu_seconds"), (2, "gpu_seconds"), (1, "trial")]:
        db.execute(
            "insert into usage_ledger (team_id, study_id, trial_id, attempt, reason, amount) "
            "values (%s, %s, %s, %s, %s, 1)",
            (team, study, trial, attempt, reason),
        )
    assert _one(db, "select count(*) from usage_ledger where trial_id = %s", trial) == 3


# --- statuses and leases -------------------------------------------------------------


def test_new_trial_is_queued_with_attempt_zero(db: psycopg.Connection) -> None:
    team = make_team(db)
    trial = make_trial(db, team, make_study(db, team))
    row = db.execute("select status, attempt from trials where id = %s", (trial,)).fetchone()
    assert row == ("QUEUED", 0)


def test_unknown_trial_status_is_rejected(db: psycopg.Connection) -> None:
    team = make_team(db)
    trial = make_trial(db, team, make_study(db, team))
    with pytest.raises(errors.CheckViolation):
        db.execute("update trials set status = 'PENDING' where id = %s", (trial,))


def test_running_trial_needs_a_worker_and_a_lease(db: psycopg.Connection) -> None:
    team = make_team(db)
    trial = make_trial(db, team, make_study(db, team))
    with pytest.raises(errors.CheckViolation):
        db.execute("update trials set status = 'RUNNING' where id = %s", (trial,))


def test_running_trial_with_lease_is_accepted(db: psycopg.Connection) -> None:
    team = make_team(db)
    trial = make_trial(db, team, make_study(db, team))
    worker = make_worker(db, team)
    db.execute(
        "update trials set status = 'RUNNING', attempt = 1, worker_id = %s, "
        "lease_expires_at = now() + interval '60 seconds' where id = %s",
        (worker, trial),
    )
    assert _one(db, "select status from trials where id = %s", trial) == "RUNNING"


def test_attempt_cannot_exceed_max_attempts(db: psycopg.Connection) -> None:
    team = make_team(db)
    trial = make_trial(db, team, make_study(db, team))
    with pytest.raises(errors.CheckViolation):
        db.execute("update trials set attempt = max_attempts + 1 where id = %s", (trial,))


def test_stopped_at_cap_must_say_which_cap(db: psycopg.Connection) -> None:
    team = make_team(db)
    study = make_study(db, team)
    with pytest.raises(errors.CheckViolation):
        db.execute("update studies set status = 'STOPPED_AT_CAP' where id = %s", (study,))


def test_stopped_at_cap_with_reason_is_accepted(db: psycopg.Connection) -> None:
    team = make_team(db)
    study = make_study(db, team)
    db.execute(
        "update studies set status = 'STOPPED_AT_CAP', stop_reason = 'max_trials' where id = %s",
        (study,),
    )
    assert _one(db, "select stop_reason from studies where id = %s", study) == "max_trials"


def test_member_role_is_admin_or_member(db: psycopg.Connection) -> None:
    team = make_team(db)
    with pytest.raises(errors.CheckViolation):
        db.execute(
            "insert into members (team_id, user_id, role) values (%s, %s, 'owner')",
            (team, uuid.uuid4()),
        )


# --- outbox and events -----------------------------------------------------------------


def test_outbox_rows_start_unpublished_with_an_event_id(db: psycopg.Connection) -> None:
    team = make_team(db)
    row = db.execute(
        "insert into outbox (team_id, routing_key, envelope) values (%s, 'trial.queued', '{}') "
        "returning event_id, published_at",
        (team,),
    ).fetchone()
    assert row is not None
    assert row[0] is not None and row[1] is None


def test_outbox_rejects_unknown_routing_keys(db: psycopg.Connection) -> None:
    team = make_team(db)
    with pytest.raises(errors.CheckViolation):
        db.execute(
            "insert into outbox (team_id, routing_key, envelope) "
            "values (%s, 'trial.exploded', '{}')",
            (team,),
        )


def test_events_are_append_only(db: psycopg.Connection) -> None:
    team = make_team(db)
    event_id = uuid.uuid4()
    db.execute(
        "insert into events (event_id, team_id, type) values (%s, %s, 'trial.queued')",
        (event_id, team),
    )
    with pytest.raises(errors.RaiseException, match="append-only"):
        db.execute("update events set type = 'x' where event_id = %s", (event_id,))


def test_reproduction_cannot_point_at_itself(db: psycopg.Connection) -> None:
    team = make_team(db)
    trial = make_trial(db, team, make_study(db, team))
    with pytest.raises(errors.CheckViolation):
        db.execute(
            "insert into reproductions "
            "(team_id, original_trial_id, rerun_trial_id, requested_by, tolerance) "
            "values (%s, %s, %s, %s, '{}')",
            (team, trial, trial, uuid.uuid4()),
        )


# --- review follow-ups (PR #7) ---------------------------------------------------------


def _run(db: psycopg.Connection, trial: uuid.UUID, worker: uuid.UUID, attempt: int) -> None:
    db.execute(
        "update trials set status = 'RUNNING', attempt = %s, worker_id = %s, "
        "lease_expires_at = now() + interval '60 seconds' where id = %s",
        (attempt, worker, trial),
    )


def test_running_trial_needs_attempt_of_at_least_one(db: psycopg.Connection) -> None:
    team = make_team(db)
    trial = make_trial(db, team, make_study(db, team))
    worker = make_worker(db, team)
    with pytest.raises(errors.CheckViolation):
        _run(db, trial, worker, attempt=0)


def test_worker_with_trials_cannot_be_deleted(db: psycopg.Connection) -> None:
    team = make_team(db)
    trial = make_trial(db, team, make_study(db, team))
    worker = make_worker(db, team)
    _run(db, trial, worker, attempt=1)
    with pytest.raises(errors.ForeignKeyViolation):
        db.execute("delete from workers where id = %s", (worker,))


def test_worker_without_trials_can_be_deleted(db: psycopg.Connection) -> None:
    team = make_team(db)
    worker = make_worker(db, team)
    db.execute("delete from workers where id = %s", (worker,))
    assert _one(db, "select count(*) from workers where id = %s", worker) == 0


def test_deleting_a_team_removes_its_running_trials_and_workers(db: psycopg.Connection) -> None:
    team = make_team(db)
    trial = make_trial(db, team, make_study(db, team))
    worker = make_worker(db, team)
    _run(db, trial, worker, attempt=1)
    db.execute("delete from teams where id = %s", (team,))
    assert _one(db, "select count(*) from trials where id = %s", trial) == 0
    assert _one(db, "select count(*) from workers where id = %s", worker) == 0


def test_enrolment_token_hash_is_unique_across_teams(db: psycopg.Connection) -> None:
    token_hash = uuid.uuid4().hex
    db.execute("insert into teams (name, enrolment_token_hash) values ('a', %s)", (token_hash,))
    with pytest.raises(errors.UniqueViolation):
        db.execute("insert into teams (name, enrolment_token_hash) values ('b', %s)", (token_hash,))


def test_claim_index_leads_with_team_id(db: psycopg.Connection) -> None:
    indexdef = _one(db, "select indexdef from pg_indexes where indexname = 'trials_queued_idx'")
    assert "(team_id, queued_at, id)" in indexdef
    assert "QUEUED" in indexdef
