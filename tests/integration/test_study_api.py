"""A12: the study API and the strategy call site, against a real Postgres.

Researchers sign in with a Supabase JWT (HS256, verified locally). Creating a
study queues its first trials in the same transaction; each finished trial
tops the queue up again until max_trials, then the study is COMPLETED.
"""

from __future__ import annotations

import base64
import hashlib
import time
import uuid
from collections.abc import Iterator
from typing import Any

import jwt
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from Backend.main import create_app
from Backend.storage import DevArtifactStore
from Backend.studies.proposals import QUEUE_DEPTH, top_up_trials

SECRET = "test-jwt-secret-not-a-real-one-0123456789"
SPACE = {
    "lr": {"type": "float", "low": 0.0001, "high": 0.1, "log": True},
    "layers": {"type": "int", "low": 1, "high": 4},
    "act": {"type": "categorical", "choices": ["relu", "gelu"]},
}
HARDWARE = {"cpu_cores": 4, "ram_gb": 16, "gpus": []}
# A well-formed cursor whose time has no timezone: rejected, not read in server time.
NAIVE_TIME_CURSOR = base64.urlsafe_b64encode(
    b'["2026-12-17T10:00:00", "00000000-0000-4000-8000-000000000000"]'
).decode()


def make_token(sub: str, *, secret: str = SECRET, **claims: Any) -> str:
    payload = {"sub": sub, "aud": "authenticated", "exp": int(time.time()) + 600, **claims}
    return jwt.encode(payload, secret, algorithm="HS256")


@pytest.fixture(scope="module")
def sql(fresh_db_url: str) -> Iterator[psycopg.Connection[Any]]:
    with psycopg.connect(fresh_db_url, autocommit=True, row_factory=dict_row) as conn:
        yield conn


def build_client(url: str, tmp: Any, **kwargs: Any) -> TestClient:
    app = create_app(
        url,
        store=DevArtifactStore(tmp),
        claim_poll_seconds=0.05,
        **{"jwt_secret": SECRET, "reaper_interval_seconds": None, **kwargs},
    )
    return TestClient(app)


@pytest.fixture(scope="module")
def client(fresh_db_url: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    with build_client(fresh_db_url, tmp_path_factory.mktemp("a")) as test_client:
        yield test_client


class Member:
    def __init__(self, sql: psycopg.Connection[Any], team_id: uuid.UUID | None = None) -> None:
        if team_id is None:
            row = sql.execute("insert into teams (name) values ('lab') returning id").fetchone()
            assert row is not None
            team_id = row["id"]
        self.team_id = team_id
        self.user_id = uuid.uuid4()
        sql.execute(
            "insert into members (team_id, user_id) values (%s, %s)", (team_id, self.user_id)
        )
        self.headers = {"Authorization": f"Bearer {make_token(str(self.user_id))}"}


def study_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": "sweep",
        "code_ref": {"kind": "upload", "upload_id": str(uuid.uuid4())},
        "dataset_ref": {"kind": "url", "url": "https://example.com/d.csv"},
        "direction": "maximize",
        "search_space": SPACE,
        "strategy": {"type": "random", "config": {}},
        "caps": {"max_trials": 20, "max_gpu_hours": 5},
    }
    body.update(overrides)
    return body


def create(client: TestClient, member: Member, **overrides: Any) -> dict[str, Any]:
    resp = client.post("/v1/studies", json=study_body(**overrides), headers=member.headers)
    assert resp.status_code == 201, resp.text
    data: dict[str, Any] = resp.json()
    return data


def trials_of(sql: psycopg.Connection[Any], study_id: str) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in sql.execute(
            "select * from trials where study_id = %s order by seq", (study_id,)
        ).fetchall()
    ]


def outbox(sql: psycopg.Connection[Any], study_id: str, key: str) -> list[dict[str, Any]]:
    return [
        r["envelope"]
        for r in sql.execute(
            "select envelope from outbox where routing_key = %s "
            "and envelope->>'study_id' = %s order by id",
            (key, study_id),
        ).fetchall()
    ]


def error_code(resp: Any) -> str:
    return str(resp.json()["error"]["code"])


# --------------------------------------------------------------------------- create


def test_create_stores_the_study_and_queues_its_first_trials(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    member = Member(sql)
    upload_id = str(uuid.uuid4())
    study = create(
        client,
        member,
        code_ref={"kind": "upload", "upload_id": upload_id},
        requirements={"min_ram_gb": 2, "min_vram_gb": 0, "requires_gpu": False},
        seed=1234,
    )

    assert study["status"] == "ACTIVE"
    assert study["code_ref"] == {
        "kind": "storage",
        "path": f"teams/{member.team_id}/uploads/{upload_id}/code.zip",
    }
    assert study["strategy_type"] == "random"
    assert study["seed"] == 1234
    assert study["image"] == "janusforge/python-cpu:3.12"
    assert study["limits"] == {"cpus": 2.0, "memory_gb": 4.0, "timeout_s": 3600}
    assert study["created_by"] == str(member.user_id)
    assert study["trial_counts"]["queued"] == QUEUE_DEPTH
    assert study["best_metric"] is None

    trials = trials_of(sql, study["id"])
    assert len(trials) == QUEUE_DEPTH
    for t in trials:
        assert set(t["params"]) == set(SPACE)
        assert 0.0001 <= t["params"]["lr"] <= 0.1
        assert t["params"]["act"] in ("relu", "gelu")
        assert (t["status"], t["team_id"], float(t["min_ram_gb"])) == (
            "QUEUED",
            member.team_id,
            2.0,
        )
    queued = outbox(sql, study["id"], "trial.queued")
    assert sorted(e["trial_id"] for e in queued) == sorted(str(t["id"]) for t in trials)


def test_max_trials_caps_the_first_batch(client: TestClient, sql: psycopg.Connection[Any]) -> None:
    study = create(client, Member(sql), caps={"max_trials": 3, "max_gpu_hours": 1})
    assert len(trials_of(sql, study["id"])) == 3


def test_same_seed_same_proposals(client: TestClient, sql: psycopg.Connection[Any]) -> None:
    member = Member(sql)
    a = create(client, member, seed=42)
    b = create(client, member, seed=42)
    c = create(client, member, seed=43)
    params = [[t["params"] for t in trials_of(sql, s["id"])] for s in (a, b, c)]
    assert params[0] == params[1]
    assert params[0] != params[2]


def test_a_seed_is_chosen_and_stored_when_missing(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    study = create(client, Member(sql))
    row = sql.execute("select seed from studies where id = %s", (study["id"],)).fetchone()
    assert row is not None and row["seed"] == study["seed"]


def test_gpu_studies_default_to_the_gpu_image(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    study = create(
        client, Member(sql), requirements={"min_vram_gb": 8, "min_ram_gb": 0, "requires_gpu": True}
    )
    assert study["image"] == "janusforge/python-gpu:3.12"
    assert {t["requires_gpu"] for t in trials_of(sql, study["id"])} == {True}


@pytest.mark.parametrize(
    "overrides",
    [
        {"search_space": {}},
        {"search_space": {"lr": {"type": "float", "low": 1, "high": 0}}},
        {"search_space": {"lr": {"type": "nope"}}},
        {"strategy": {"type": "tpe", "config": {}}},
        {"strategy": {"type": "genetic", "config": {}}},
        {"image": "ubuntu:latest"},
        {"code_ref": {"kind": "upload", "upload_id": "../../other-team"}},
        {"code_ref": {"kind": "storage", "path": "teams/x/uploads/y/code.zip"}},
        {"dataset_ref": {"kind": "upload", "upload_id": str(uuid.uuid4())}},
        {"limits": {"cpus": 2, "memory_gb": 4, "timeout_s": 999_999}},
        {"limits": {"cpus": 0, "memory_gb": 4, "timeout_s": 60}},
        {"caps": {"max_trials": 0, "max_gpu_hours": 1}},
        {"caps": {"max_trials": 5, "max_gpu_hours": 1, "max_llm_tokens": 10}},
        {"seed": -1},
        {"caps": {"max_trials": 5, "max_gpu_hours": 0}},
        {"dataset_ref": {"kind": "url", "url": "http://example.com/d.csv"}},
        {"dataset_ref": {"kind": "url", "url": "file:///etc/passwd"}},
        {"dataset_ref": {"kind": "url", "url": "https:///no-host"}},
        {"dataset_ref": {"kind": "url", "url": "https://example.com/" + "x" * 2048}},
        {"search_space": {f"p{i}": {"type": "int", "low": 0, "high": 1} for i in range(65)}},
        {"search_space": {"c": {"type": "categorical", "choices": list(range(1001))}}},
        {"search_space": {"x": {"type": "float", "low": -1e308, "high": 1e308, "step": 1}}},
        {"search_space": {"n": {"type": "int", "low": 1, "high": 10**300, "log": True}}},
        {"strategy": {"type": "random", "config": {"blob": "x" * 70_000}}},
        {"direction": "sideways"},
        {"name": ""},
    ],
)
def test_create_rejects_invalid_studies(
    client: TestClient, sql: psycopg.Connection[Any], overrides: dict[str, Any]
) -> None:
    member = Member(sql)
    resp = client.post("/v1/studies", json=study_body(**overrides), headers=member.headers)
    assert resp.status_code == 422, resp.text
    assert error_code(resp) == "validation_error"
    row = sql.execute(
        "select count(*) as n from studies where team_id = %s", (member.team_id,)
    ).fetchone()
    assert row is not None and row["n"] == 0


# --------------------------------------------------------------------------- auth


def test_missing_and_bad_tokens_are_unauthorized(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    member = Member(sql)
    sub = str(member.user_id)
    bad = [
        None,
        "not-a-jwt",
        make_token(sub, secret="some-other-secret-0123456789abcdef"),
        make_token(sub, exp=int(time.time()) - 10),
        make_token(sub, aud="anon"),
        make_token("not-a-uuid"),
        jwt.encode({"sub": sub, "aud": "authenticated"}, SECRET, algorithm="HS256"),  # no exp
    ]
    for token in bad:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        for resp in (
            client.get("/v1/studies", headers=headers),
            client.post("/v1/studies", json=study_body(), headers=headers),
        ):
            assert resp.status_code == 401, (token, resp.text)
            assert error_code(resp) == "unauthorized"


def test_a_worker_token_is_not_a_researcher_token(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    enrol = f"enrol-{uuid.uuid4().hex}"
    team = sql.execute(
        "insert into teams (name, enrolment_token_hash) values ('w', %s) returning id",
        (hashlib.sha256(enrol.encode()).hexdigest(),),
    ).fetchone()
    assert team is not None
    reg = client.post(
        "/v1/workers/register",
        json={"name": "box", "hardware": HARDWARE, "slots": 1},
        headers={"Authorization": f"Bearer {enrol}"},
    ).json()
    resp = client.get("/v1/studies", headers={"Authorization": f"Bearer {reg['worker_token']}"})
    assert resp.status_code == 401


def test_non_members_and_multi_team_users_are_forbidden(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    stranger = {"Authorization": f"Bearer {make_token(str(uuid.uuid4()))}"}
    assert client.get("/v1/studies", headers=stranger).status_code == 403

    member = Member(sql)
    other = sql.execute("insert into teams (name) values ('b') returning id").fetchone()
    assert other is not None
    sql.execute(
        "insert into members (team_id, user_id) values (%s, %s)", (other["id"], member.user_id)
    )
    resp = client.get("/v1/studies", headers=member.headers)
    assert resp.status_code == 403
    assert error_code(resp) == "forbidden"


def test_researcher_api_needs_the_jwt_secret(
    fresh_db_url: str, sql: psycopg.Connection[Any], tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SUPABASE_JWT_SECRET", raising=False)
    member = Member(sql)
    app = create_app(
        fresh_db_url,
        store=DevArtifactStore(tmp_path),
        jwt_secret=None,
        reaper_interval_seconds=None,
    )
    with TestClient(app, raise_server_exceptions=False) as unconfigured:
        resp = unconfigured.get("/v1/studies", headers=member.headers)
    assert resp.status_code == 500
    assert error_code(resp) == "internal"


# --------------------------------------------------------------------------- list and read


def test_list_is_newest_first_and_paginates(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    member = Member(sql)
    made = [
        create(client, member, name=f"s{i}", caps={"max_trials": 1, "max_gpu_hours": 1})
        for i in range(5)
    ]
    expected = [s["id"] for s in reversed(made)]

    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        params: dict[str, Any] = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        page = client.get("/v1/studies", params=params, headers=member.headers).json()
        seen += [s["id"] for s in page["items"]]
        pages += 1
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == expected
    assert pages == 3
    first = client.get("/v1/studies", headers=member.headers).json()
    assert {"id", "name", "status", "strategy_type", "direction", "created_at"} <= set(
        first["items"][0]
    )
    assert first["next_cursor"] is None


@pytest.mark.parametrize(
    "params",
    [
        {"cursor": "!!!"},
        {"cursor": "bm90LWpzb24"},
        {"cursor": NAIVE_TIME_CURSOR},
        {"limit": 0},
        {"limit": 201},
    ],
)
def test_list_rejects_bad_paging(
    client: TestClient, sql: psycopg.Connection[Any], params: dict[str, Any]
) -> None:
    resp = client.get("/v1/studies", params=params, headers=Member(sql).headers)
    assert resp.status_code == 422
    assert error_code(resp) == "validation_error"


def test_teams_never_see_each_others_studies(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    alice, bob = Member(sql), Member(sql)
    study = create(client, alice)
    assert client.get("/v1/studies", headers=bob.headers).json()["items"] == []
    resp = client.get(f"/v1/studies/{study['id']}", headers=bob.headers)
    assert resp.status_code == 404
    assert error_code(resp) == "not_found"
    teammate = Member(sql, alice.team_id)
    assert client.get(f"/v1/studies/{study['id']}", headers=teammate.headers).status_code == 200


# --------------------------------------------------------------------------- strategy call site


def run_worker_once(client: TestClient, auth: dict[str, str], metric: float) -> str | None:
    claimed = client.post("/v1/trials/claim?wait=0", json={"slots_free": 1}, headers=auth)
    if claimed.status_code == 204:
        return None
    a = claimed.json()
    done = client.post(
        f"/v1/trials/{a['trial_id']}/result",
        json={"attempt": a["attempt"], "status": "FAILED", "error": "x", "gpu_seconds": 1}
        if metric < 0
        else {
            "attempt": a["attempt"],
            "status": "SUCCEEDED",
            "metric": metric,
            "gpu_seconds": 1,
            "bundle": {
                "code_sha256": "a" * 64,
                "image_digest": "sha256:" + "b" * 64,
                "dataset_sha256": "c" * 64,
                "seed": a["seed"],
                "params": a["params"],
                "python_version": "3.12",
                "libraries": {},
                "hardware": {"cpu_cores": 4, "ram_gb": 16, "gpu": None},
                "started_at": "2026-12-17T10:00:00Z",
                "finished_at": "2026-12-17T10:01:00Z",
            },
        },
        headers=auth,
    )
    assert done.status_code == 204, done.text
    return str(a["trial_id"])


def worker_for(
    client: TestClient, sql: psycopg.Connection[Any], team_id: uuid.UUID
) -> dict[str, str]:
    enrol = f"enrol-{uuid.uuid4().hex}"
    sql.execute(
        "update teams set enrolment_token_hash = %s where id = %s",
        (hashlib.sha256(enrol.encode()).hexdigest(), team_id),
    )
    reg = client.post(
        "/v1/workers/register",
        json={"name": "box", "hardware": HARDWARE, "slots": 1},
        headers={"Authorization": f"Bearer {enrol}"},
    ).json()
    return {"Authorization": f"Bearer {reg['worker_token']}"}


def test_finished_trials_top_up_the_queue_until_the_study_completes(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    member = Member(sql)
    max_trials = QUEUE_DEPTH + 3
    study = create(client, member, caps={"max_trials": max_trials, "max_gpu_hours": 5})
    auth = worker_for(client, sql, member.team_id)

    metrics = [0.1 * i for i in range(max_trials)]
    metrics[2] = -1  # one FAILED trial still counts toward max_trials
    for done, metric in enumerate(metrics, start=1):
        assert run_worker_once(client, auth, metric) is not None
        rows = trials_of(sql, study["id"])
        queued = sum(1 for t in rows if t["status"] == "QUEUED")
        assert len(rows) == min(done + QUEUE_DEPTH, max_trials)
        assert queued == min(QUEUE_DEPTH, max_trials - done)

    assert run_worker_once(client, auth, 1.0) is None  # nothing left to claim
    final = client.get(f"/v1/studies/{study['id']}", headers=member.headers).json()
    assert final["status"] == "COMPLETED"
    assert final["finished_at"] is not None
    assert final["trial_counts"] == {
        "queued": 0,
        "running": 0,
        "succeeded": max_trials - 1,
        "failed": 1,
        "cancelled": 0,
    }
    assert final["best_metric"] == pytest.approx(max(metrics))
    stopped = outbox(sql, study["id"], "study.stopped")
    assert len(stopped) == 1
    assert stopped[0]["payload"] == {"status": "COMPLETED", "reason": "no_trials_left"}
    assert len(outbox(sql, study["id"], "trial.queued")) == max_trials


def test_top_up_is_idempotent(
    sql: psycopg.Connection[Any], client: TestClient, fresh_db_url: str
) -> None:
    study = create(client, Member(sql), caps={"max_trials": 50, "max_gpu_hours": 1})
    with psycopg.connect(fresh_db_url, row_factory=dict_row) as conn:
        again = top_up_trials(conn, uuid.UUID(study["id"]))
        conn.commit()
    assert again.queued == [] and not again.completed
    assert len(trials_of(sql, study["id"])) == QUEUE_DEPTH


def test_rabbitmq_mode_leaves_proposals_to_the_consumer(
    fresh_db_url: str, sql: psycopg.Connection[Any], tmp_path: Any
) -> None:
    member = Member(sql)
    with build_client(fresh_db_url, tmp_path, events_mode="rabbitmq") as broker_client:
        study = create(broker_client, member, caps={"max_trials": 20, "max_gpu_hours": 1})
        auth = worker_for(broker_client, sql, member.team_id)
        assert run_worker_once(broker_client, auth, 0.5) is not None
    assert len(trials_of(sql, study["id"])) == QUEUE_DEPTH  # no inline top-up
    assert len(outbox(sql, study["id"], "trial.finished")) == 1


def test_a_short_jwt_secret_is_refused(
    fresh_db_url: str, sql: psycopg.Connection[Any], tmp_path: Any
) -> None:
    member = Member(sql)
    weak = "short-secret"
    app = create_app(
        fresh_db_url,
        store=DevArtifactStore(tmp_path),
        jwt_secret=weak,
        reaper_interval_seconds=None,
    )
    token = make_token(str(member.user_id), secret=weak)
    with TestClient(app) as weak_client:
        resp = weak_client.get("/v1/studies", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 500


def test_the_gpu_hours_cap_stops_the_study(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    member = Member(sql)
    study = create(client, member, caps={"max_trials": 100, "max_gpu_hours": 0.001})
    auth = worker_for(client, sql, member.team_id)
    # One trial reports 1 GPU second: below 3.6 s, so the queue is topped up.
    assert run_worker_once(client, auth, 0.5) is not None
    assert len(trials_of(sql, study["id"])) == QUEUE_DEPTH + 1
    # Spend past the cap: nothing new is proposed while the rest drain.
    sql.execute(
        "update trials set gpu_seconds = 10 where study_id = %s and status = 'SUCCEEDED'",
        (study["id"],),
    )
    while run_worker_once(client, auth, 0.5) is not None:
        pass
    assert len(trials_of(sql, study["id"])) == QUEUE_DEPTH + 1
    final = client.get(f"/v1/studies/{study['id']}", headers=member.headers).json()
    assert (final["status"], final["stop_reason"]) == ("STOPPED_AT_CAP", "max_gpu_hours")
    stopped = outbox(sql, study["id"], "study.stopped")
    assert [e["payload"] for e in stopped] == [
        {"status": "STOPPED_AT_CAP", "reason": "max_gpu_hours"}
    ]
