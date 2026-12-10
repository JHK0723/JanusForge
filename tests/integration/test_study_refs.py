"""Studies refuse refs a claim could not hand to a worker (migration 20261210140000).

Review note on #14, for A12: POST /v1/studies receives code_ref as
{"kind": "upload", ...}; the study API must store {"kind": "storage", "path": ...}
before insert, because the claim builds TrialAssignment.code_ref from it.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import psycopg
import pytest

from Backend.api.worker_schemas import CodeRef, DatasetRef, Limits

GOOD_CODE = {"kind": "storage", "path": "studies/s1/code.zip"}
GOOD_DATA = {"kind": "url", "url": "https://example.com/d.csv"}
GOOD_LIMITS = {"cpus": 2, "memory_gb": 4, "timeout_s": 600}


def insert_study(db: psycopg.Connection, **refs: Any) -> None:
    team = db.execute("insert into teams (name) values ('lab') returning id").fetchone()
    assert team is not None
    values = {"code_ref": GOOD_CODE, "dataset_ref": GOOD_DATA, "limits": GOOD_LIMITS, **refs}
    db.execute(
        "insert into studies (team_id, created_by, name, code_ref, dataset_ref, direction, "
        "search_space, strategy_type, max_trials, max_gpu_hours, image, limits) "
        "values (%s, %s, 's', %s, %s, 'minimize', '{}', 'random', 1, 1, 'img', %s)",
        (
            team[0],
            uuid.uuid4(),
            json.dumps(values["code_ref"]),
            json.dumps(values["dataset_ref"]),
            json.dumps(values["limits"]),
        ),
    )


def assert_refused(db: psycopg.Connection, constraint: str, **refs: Any) -> None:
    with pytest.raises(psycopg.errors.CheckViolation) as exc, db.transaction():
        insert_study(db, **refs)
    assert exc.value.diag.constraint_name == constraint


def test_a_claimable_study_is_accepted_and_parses_as_an_assignment(
    db: psycopg.Connection,
) -> None:
    insert_study(db)
    row = db.execute("select code_ref, dataset_ref, limits from studies").fetchone()
    assert row is not None
    # What the database accepts, the claim can turn into an assignment.
    CodeRef.model_validate(row[0])
    DatasetRef.model_validate(row[1])
    Limits.model_validate(row[2])


def test_an_upload_ref_must_be_resolved_before_insert(db: psycopg.Connection) -> None:
    assert_refused(
        db, "studies_code_ref_is_storage", code_ref={"kind": "upload", "upload_id": "u1"}
    )


@pytest.mark.parametrize(
    "code_ref",
    [
        {"kind": "storage"},
        {"kind": "storage", "path": ""},
        {"kind": "storage", "path": 7},
        {"kind": "storage", "path": "/etc/passwd"},
        {"kind": "storage", "path": "studies/../other-team/code.zip"},
        {"kind": "storage", "path": ".."},
        {"kind": "storage", "path": "x" * 1025},
        {"path": "studies/s1/code.zip"},
        "studies/s1/code.zip",
        ["storage"],
    ],
)
def test_bad_code_refs_are_refused(db: psycopg.Connection, code_ref: Any) -> None:
    assert_refused(db, "studies_code_ref_is_storage", code_ref=code_ref)


def test_dots_inside_a_name_are_fine(db: psycopg.Connection) -> None:
    insert_study(db, code_ref={"kind": "storage", "path": "studies/s1/code..v2.zip"})


@pytest.mark.parametrize(
    "dataset_ref",
    [
        {"kind": "upload", "upload_id": "d1"},
        {"kind": "url"},
        {"kind": "url", "url": ""},
        {"kind": "url", "url": 1},
        None,
    ],
)
def test_bad_dataset_refs_are_refused(db: psycopg.Connection, dataset_ref: Any) -> None:
    assert_refused(db, "studies_dataset_ref_is_url", dataset_ref=dataset_ref)


@pytest.mark.parametrize(
    "limits",
    [
        {"cpus": 0, "memory_gb": 4, "timeout_s": 600},
        {"cpus": 2, "memory_gb": -1, "timeout_s": 600},
        {"cpus": 2, "memory_gb": 4, "timeout_s": 0},
        {"cpus": 2, "memory_gb": 4, "timeout_s": 1.5},
        {"cpus": "2", "memory_gb": 4, "timeout_s": 600},
        {"cpus": 2, "memory_gb": 4},
        [],
    ],
)
def test_bad_limits_are_refused(db: psycopg.Connection, limits: Any) -> None:
    assert_refused(db, "studies_limits_are_positive", limits=limits)
