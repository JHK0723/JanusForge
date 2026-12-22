"""A8: the real worker API (Contract.md section 6) against a real Postgres.

Each test makes its own team, so tests share one database without seeing each
other's rows. Fencing is checked end to end: stale_attempt, lease_lost,
team isolation, and an idempotent result.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from Backend.main import create_app
from Backend.storage import DevArtifactStore

HARDWARE = {"cpu_cores": 4, "ram_gb": 16, "gpus": [{"index": 0, "name": "RTX", "vram_gb": 8}]}


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture(scope="module")
def sql(fresh_db_url: str) -> Iterator[psycopg.Connection[Any]]:
    with psycopg.connect(fresh_db_url, autocommit=True, row_factory=dict_row) as conn:
        yield conn


@pytest.fixture(scope="module")
def storage_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("artifacts")


@pytest.fixture(scope="module")
def client(fresh_db_url: str, storage_root: Path) -> Iterator[TestClient]:
    app = create_app(
        fresh_db_url,
        store=DevArtifactStore(storage_root),
        lease_seconds=60,
        claim_poll_seconds=0.05,
        reaper_interval_seconds=None,  # these tests expire leases by hand
    )
    with TestClient(app) as test_client:
        yield test_client


# --------------------------------------------------------------------------- helpers


def new_team(sql: psycopg.Connection[Any]) -> tuple[uuid.UUID, str]:
    token = f"enrol-{uuid.uuid4().hex}"
    row = sql.execute(
        "insert into teams (name, enrolment_token_hash) values ('t', %s) returning id",
        (sha256(token),),
    ).fetchone()
    assert row is not None
    return row["id"], token


def new_study(sql: psycopg.Connection[Any], team_id: uuid.UUID, **overrides: Any) -> uuid.UUID:
    values: dict[str, Any] = {
        "team_id": team_id,
        "created_by": uuid.uuid4(),
        "name": "s",
        "code_ref": Jsonb({"kind": "storage", "path": "studies/x/code.zip"}),
        "dataset_ref": Jsonb({"kind": "url", "url": "https://example.com/d.csv"}),
        "direction": "minimize",
        "search_space": Jsonb({}),
        "strategy_type": "random",
        "max_trials": 10,
        "max_gpu_hours": 1,
        "image": "janusforge/python-cpu:3.12",
        "limits": Jsonb({"cpus": 2, "memory_gb": 4, "timeout_s": 600}),
    }
    values.update(overrides)
    cols = ", ".join(values)
    params = ", ".join(f"%({k})s" for k in values)
    row = sql.execute(
        f"insert into studies ({cols}) values ({params}) returning id",  # noqa: S608
        values,
    ).fetchone()
    assert row is not None
    study_id: uuid.UUID = row["id"]
    return study_id


def queue_trial(
    sql: psycopg.Connection[Any], team_id: uuid.UUID, study_id: uuid.UUID, **overrides: Any
) -> uuid.UUID:
    values: dict[str, Any] = {
        "team_id": team_id,
        "study_id": study_id,
        "params": Jsonb({"lr": 0.1}),
        "seed": 7,
    }
    values.update(overrides)
    cols = ", ".join(values)
    params = ", ".join(f"%({k})s" for k in values)
    row = sql.execute(
        f"insert into trials ({cols}) values ({params}) returning id",  # noqa: S608
        values,
    ).fetchone()
    assert row is not None
    trial_id: uuid.UUID = row["id"]
    return trial_id


def trial(sql: psycopg.Connection[Any], trial_id: uuid.UUID) -> dict[str, Any]:
    row = sql.execute("select * from trials where id = %s", (trial_id,)).fetchone()
    assert row is not None
    return dict(row)


def register(client: TestClient, enrol: str, **body: Any) -> tuple[str, dict[str, str]]:
    payload = {"name": "box", "hardware": HARDWARE, "slots": 2, "labels": {"site": "lab"}}
    payload.update(body)
    resp = client.post(
        "/v1/workers/register", json=payload, headers={"Authorization": f"Bearer {enrol}"}
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    return data["worker_id"], {"Authorization": f"Bearer {data['worker_token']}"}


def claim(client: TestClient, auth: dict[str, str], wait: int = 0) -> Any:
    return client.post(f"/v1/trials/claim?wait={wait}", json={"slots_free": 1}, headers=auth)


def setup_running(
    client: TestClient, sql: psycopg.Connection[Any]
) -> tuple[uuid.UUID, dict[str, str], str, int]:
    """A team with one worker that has claimed one trial."""
    team_id, enrol = new_team(sql)
    worker_id, auth = register(client, enrol)
    study_id = new_study(sql, team_id)
    trial_id = queue_trial(sql, team_id, study_id)
    resp = claim(client, auth)
    assert resp.status_code == 200, resp.text
    assert resp.json()["trial_id"] == str(trial_id)
    return trial_id, auth, worker_id, resp.json()["attempt"]


def bundle() -> dict[str, Any]:
    return {
        "code_sha256": "a" * 64,
        "image_digest": "sha256:" + "b" * 64,
        "dataset_sha256": "c" * 64,
        "seed": 7,
        "params": {"lr": 0.1},
        "python_version": "3.12.4",
        "libraries": {"numpy": "2.0.0"},
        "hardware": {"cpu_cores": 4, "ram_gb": 16, "gpu": None},
        "started_at": "2026-12-10T10:00:00Z",
        "finished_at": "2026-12-10T10:05:00Z",
    }


def success(attempt: int, artifacts: list[str] | None = None, metric: float = 0.25) -> Any:
    return {
        "attempt": attempt,
        "status": "SUCCEEDED",
        "metric": metric,
        "bundle": bundle(),
        "gpu_seconds": 12.5,
        "artifacts": artifacts or [],
    }


def error_code(resp: Any) -> str:
    return str(resp.json()["error"]["code"])


# --------------------------------------------------------------------------- register


def test_register_stores_only_a_hash_of_the_worker_token(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    team_id, enrol = new_team(sql)
    worker_id, auth = register(client, enrol)
    token = auth["Authorization"].removeprefix("Bearer ")

    row = sql.execute("select * from workers where id = %s", (worker_id,)).fetchone()
    assert row is not None
    assert row["team_id"] == team_id
    assert row["token_hash"] == sha256(token)
    assert token not in str(dict(row))
    assert (row["cpu_cores"], float(row["ram_gb"]), float(row["max_vram_gb"])) == (4, 16.0, 8.0)
    assert (row["gpu_count"], row["slots"], row["slots_free"]) == (1, 2, 2)
    assert row["labels"] == {"site": "lab"}


@pytest.mark.parametrize("header", [None, "Bearer nope", "Bearer "])
def test_register_rejects_a_bad_enrolment_token(client: TestClient, header: str | None) -> None:
    headers = {"Authorization": header} if header else {}
    resp = client.post(
        "/v1/workers/register",
        json={"name": "x", "hardware": HARDWARE, "slots": 1},
        headers=headers,
    )
    assert resp.status_code == 401
    assert error_code(resp) == "unauthorized"
    assert resp.json()["error"]["request_id"] == resp.headers["X-Request-ID"]


def test_worker_token_is_not_an_enrolment_token(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    _, enrol = new_team(sql)
    _, auth = register(client, enrol)
    resp = client.post(
        "/v1/workers/register",
        json={"name": "x", "hardware": HARDWARE, "slots": 1},
        headers=auth,
    )
    assert resp.status_code == 401


# --------------------------------------------------------------------------- heartbeat


def test_heartbeat_records_slots_and_new_hardware(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    _, enrol = new_team(sql)
    worker_id, auth = register(client, enrol)
    sql.execute("update workers set last_heartbeat_at = null where id = %s", (worker_id,))
    hw = {"cpu_cores": 8, "ram_gb": 32, "gpus": []}
    resp = client.post(
        "/v1/workers/heartbeat",
        json={"worker_id": worker_id, "slots_free": 1, "hardware": hw},
        headers=auth,
    )
    assert resp.status_code == 204, resp.text
    row = sql.execute("select * from workers where id = %s", (worker_id,)).fetchone()
    assert row is not None
    assert row["last_heartbeat_at"] is not None
    assert (row["slots_free"], row["cpu_cores"], row["gpu_count"]) == (1, 8, 0)
    assert float(row["max_vram_gb"]) == 0


def test_heartbeat_rejects_another_worker_id_and_too_many_slots(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    _, enrol = new_team(sql)
    worker_id, auth = register(client, enrol)
    other = client.post(
        "/v1/workers/heartbeat",
        json={"worker_id": str(uuid.uuid4()), "slots_free": 0},
        headers=auth,
    )
    assert other.status_code == 403
    assert error_code(other) == "forbidden"
    too_many = client.post(
        "/v1/workers/heartbeat", json={"worker_id": worker_id, "slots_free": 3}, headers=auth
    )
    assert too_many.status_code == 422
    assert error_code(too_many) == "validation_error"


def test_revoked_worker_is_unauthorized(client: TestClient, sql: psycopg.Connection[Any]) -> None:
    _, enrol = new_team(sql)
    worker_id, auth = register(client, enrol)
    sql.execute("update workers set revoked_at = now() where id = %s", (worker_id,))
    resp = client.post(
        "/v1/workers/heartbeat", json={"worker_id": worker_id, "slots_free": 0}, headers=auth
    )
    assert resp.status_code == 401
    assert claim(client, auth).status_code == 401


# --------------------------------------------------------------------------- claim


def test_claim_returns_the_assignment_from_trial_and_study(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    team_id, enrol = new_team(sql)
    worker_id, auth = register(client, enrol)
    study_id = new_study(sql, team_id, min_ram_gb=2)
    trial_id = queue_trial(sql, team_id, study_id, min_ram_gb=2, min_vram_gb=4)

    resp = claim(client, auth)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["trial_id"] == str(trial_id)
    assert body["study_id"] == str(study_id)
    assert body["attempt"] == 1
    assert body["params"] == {"lr": 0.1}
    assert body["seed"] == 7
    assert body["code_ref"] == {"kind": "storage", "path": "studies/x/code.zip"}
    assert body["dataset_ref"] == {"kind": "url", "url": "https://example.com/d.csv"}
    assert body["requirements"] == {"min_vram_gb": 4.0, "min_ram_gb": 2.0, "requires_gpu": False}
    assert body["image"] == "janusforge/python-cpu:3.12"
    assert body["limits"] == {"cpus": 2.0, "memory_gb": 4.0, "timeout_s": 600}
    row = trial(sql, trial_id)
    assert row["status"] == "RUNNING"
    assert str(row["worker_id"]) == worker_id
    assert row["lease_expires_at"] is not None


def test_claim_with_no_free_slot_answers_204_and_takes_nothing(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    team_id, enrol = new_team(sql)
    _, auth = register(client, enrol)
    trial_id = queue_trial(sql, team_id, new_study(sql, team_id))
    resp = client.post("/v1/trials/claim?wait=5", json={"slots_free": 0}, headers=auth)
    assert resp.status_code == 204
    assert trial(sql, trial_id)["status"] == "QUEUED"


def test_claim_never_crosses_teams(client: TestClient, sql: psycopg.Connection[Any]) -> None:
    other_team, _ = new_team(sql)
    queue_trial(sql, other_team, new_study(sql, other_team))
    _, enrol = new_team(sql)
    _, auth = register(client, enrol)
    assert claim(client, auth).status_code == 204


def test_claim_waits_up_to_wait_then_answers_204(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    _, enrol = new_team(sql)
    _, auth = register(client, enrol)
    t0 = time.monotonic()
    resp = claim(client, auth, wait=1)
    elapsed = time.monotonic() - t0
    assert resp.status_code == 204
    assert 0.9 <= elapsed < 3


def test_claim_long_poll_returns_a_trial_queued_while_waiting(
    client: TestClient, sql: psycopg.Connection[Any], fresh_db_url: str
) -> None:
    team_id, enrol = new_team(sql)
    _, auth = register(client, enrol)
    study_id = new_study(sql, team_id)
    queued: list[uuid.UUID] = []

    def queue_later() -> None:
        time.sleep(0.4)
        with psycopg.connect(fresh_db_url, autocommit=True, row_factory=dict_row) as conn:
            queued.append(queue_trial(conn, team_id, study_id))

    thread = threading.Thread(target=queue_later)
    t0 = time.monotonic()
    thread.start()
    resp = claim(client, auth, wait=10)
    elapsed = time.monotonic() - t0
    thread.join()

    assert resp.status_code == 200, resp.text
    assert resp.json()["trial_id"] == str(queued[0])
    assert elapsed < 3


def test_claim_wait_above_60_is_rejected(client: TestClient, sql: psycopg.Connection[Any]) -> None:
    _, enrol = new_team(sql)
    _, auth = register(client, enrol)
    resp = claim(client, auth, wait=61)
    assert resp.status_code == 422
    assert error_code(resp) == "validation_error"


def test_claim_rolls_back_when_the_assignment_cannot_be_built(
    client: TestClient, sql: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The studies table refuses refs a claim cannot read (migration
    # 20261210140000), so simulate the failure inside the claim instead.
    def broken(*_a: Any, **_kw: Any) -> Any:
        raise ValueError("stored limits do not validate")

    monkeypatch.setattr("Backend.api.worker_api.Limits.model_validate", broken)
    team_id, enrol = new_team(sql)
    _, auth = register(client, enrol)
    trial_id = queue_trial(sql, team_id, new_study(sql, team_id))
    lenient = TestClient(client.app, raise_server_exceptions=False)
    resp = lenient.post("/v1/trials/claim?wait=0", json={"slots_free": 1}, headers=auth)
    assert resp.status_code == 500
    assert error_code(resp) == "internal"
    row = trial(sql, trial_id)
    assert (row["status"], row["attempt"], row["worker_id"]) == ("QUEUED", 0, None)


# --------------------------------------------------------------------------- fencing


def test_trial_heartbeat_extends_the_lease(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    trial_id, auth, _, attempt = setup_running(client, sql)
    sql.execute(
        "update trials set lease_expires_at = now() + interval '5 seconds' where id = %s",
        (trial_id,),
    )
    resp = client.post(f"/v1/trials/{trial_id}/heartbeat", json={"attempt": attempt}, headers=auth)
    assert resp.status_code == 200, resp.text
    row = sql.execute(
        "select lease_expires_at - now() > interval '50 seconds' as extended "
        "from trials where id = %s",
        (trial_id,),
    ).fetchone()
    assert row is not None and row["extended"]


def test_stale_attempt_after_another_worker_reclaims(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    trial_id, auth, _, attempt = setup_running(client, sql)
    team_id = trial(sql, trial_id)["team_id"]
    # The reaper requeues the expired lease; a second worker of the team claims it.
    sql.execute(
        "update trials set status = 'QUEUED', worker_id = null, lease_expires_at = null "
        "where id = %s",
        (trial_id,),
    )
    enrol = f"second-{uuid.uuid4().hex}"
    sql.execute(
        "update teams set enrolment_token_hash = %s where id = %s", (sha256(enrol), team_id)
    )
    _, auth2 = register(client, enrol)
    second = claim(client, auth2)
    assert second.status_code == 200
    assert second.json()["attempt"] == attempt + 1

    for path, body in [
        ("heartbeat", {"attempt": attempt}),
        ("upload-url", {"attempt": attempt, "name": "a.log", "size_bytes": 3}),
        ("result", success(attempt)),
    ]:
        resp = client.post(f"/v1/trials/{trial_id}/{path}", json=body, headers=auth)
        assert resp.status_code == 409, (path, resp.text)
        assert error_code(resp) == "stale_attempt"
    # The new holder is untouched.
    assert trial(sql, trial_id)["status"] == "RUNNING"


def test_lease_lost_when_requeued(client: TestClient, sql: psycopg.Connection[Any]) -> None:
    trial_id, auth, _, attempt = setup_running(client, sql)
    sql.execute(
        "update trials set status = 'QUEUED', worker_id = null, lease_expires_at = null "
        "where id = %s",
        (trial_id,),
    )
    resp = client.post(f"/v1/trials/{trial_id}/heartbeat", json={"attempt": attempt}, headers=auth)
    assert resp.status_code == 409
    assert error_code(resp) == "lease_lost"


def test_lease_lost_when_requeued_keeping_the_worker(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    trial_id, auth, _, attempt = setup_running(client, sql)
    sql.execute(
        "update trials set status = 'QUEUED', lease_expires_at = null where id = %s", (trial_id,)
    )
    resp = client.post(f"/v1/trials/{trial_id}/heartbeat", json={"attempt": attempt}, headers=auth)
    assert resp.status_code == 409
    assert error_code(resp) == "lease_lost"


def test_lease_lost_when_the_lease_expired(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    trial_id, auth, _, attempt = setup_running(client, sql)
    sql.execute(
        "update trials set lease_expires_at = now() - interval '1 second' where id = %s",
        (trial_id,),
    )
    for path, body in [
        ("heartbeat", {"attempt": attempt}),
        ("result", success(attempt)),
    ]:
        resp = client.post(f"/v1/trials/{trial_id}/{path}", json=body, headers=auth)
        assert resp.status_code == 409, path
        assert error_code(resp) == "lease_lost"
    assert trial(sql, trial_id)["status"] == "RUNNING"  # left for the reaper


def test_lease_lost_when_cancelled(client: TestClient, sql: psycopg.Connection[Any]) -> None:
    trial_id, auth, _, attempt = setup_running(client, sql)
    sql.execute(
        "update trials set status = 'CANCELLED', lease_expires_at = null where id = %s",
        (trial_id,),
    )
    resp = client.post(f"/v1/trials/{trial_id}/result", json=success(attempt), headers=auth)
    assert resp.status_code == 409
    assert error_code(resp) == "lease_lost"
    assert trial(sql, trial_id)["status"] == "CANCELLED"


def test_future_attempt_is_stale(client: TestClient, sql: psycopg.Connection[Any]) -> None:
    trial_id, auth, _, attempt = setup_running(client, sql)
    resp = client.post(
        f"/v1/trials/{trial_id}/heartbeat", json={"attempt": attempt + 1}, headers=auth
    )
    assert resp.status_code == 409
    assert error_code(resp) == "stale_attempt"


def test_other_teams_trial_is_not_found(client: TestClient, sql: psycopg.Connection[Any]) -> None:
    trial_id, _, _, attempt = setup_running(client, sql)
    _, enrol = new_team(sql)
    _, outsider = register(client, enrol)
    for path, body in [
        ("heartbeat", {"attempt": attempt}),
        ("upload-url", {"attempt": attempt, "name": "a.log", "size_bytes": 3}),
        ("result", success(attempt)),
    ]:
        resp = client.post(f"/v1/trials/{trial_id}/{path}", json=body, headers=outsider)
        assert resp.status_code == 404, path
        assert error_code(resp) == "not_found"
    unknown = client.post(
        f"/v1/trials/{uuid.uuid4()}/heartbeat", json={"attempt": 1}, headers=outsider
    )
    assert unknown.status_code == 404
    assert trial(sql, trial_id)["status"] == "RUNNING"


# --------------------------------------------------------------------------- uploads


def test_upload_url_round_trip(
    client: TestClient, sql: psycopg.Connection[Any], storage_root: Path
) -> None:
    trial_id, auth, _, attempt = setup_running(client, sql)
    resp = client.post(
        f"/v1/trials/{trial_id}/upload-url",
        json={"attempt": attempt, "name": "train.log", "size_bytes": 5},
        headers=auth,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["path"] == f"trials/{trial_id}/{attempt}/train.log"

    put = client.put(body["url"], content=b"hello")
    assert put.status_code == 200, put.text
    assert (storage_root / body["path"]).read_bytes() == b"hello"


def test_upload_rejects_tampering_and_wrong_sizes(
    client: TestClient, sql: psycopg.Connection[Any], storage_root: Path
) -> None:
    trial_id, auth, _, attempt = setup_running(client, sql)
    url = client.post(
        f"/v1/trials/{trial_id}/upload-url",
        json={"attempt": attempt, "name": "a.txt", "size_bytes": 4},
        headers=auth,
    ).json()["url"]

    assert client.put(url, content=b"12345").status_code == 413
    assert client.put(url, content=b"12").status_code == 422
    bigger = url.replace("size=4", "size=400")
    assert client.put(bigger, content=b"x" * 400).status_code == 401
    other_name = url.replace("a.txt", "b.txt")
    assert client.put(other_name, content=b"1234").status_code == 401
    assert not (storage_root / f"trials/{trial_id}/{attempt}/b.txt").exists()
    assert not (storage_root / f"trials/{trial_id}/{attempt}/a.txt").exists()


@pytest.mark.parametrize("name", ["..", "../x", "a/b", "", "x" * 201])
def test_upload_url_rejects_bad_names(
    client: TestClient, sql: psycopg.Connection[Any], name: str
) -> None:
    trial_id, auth, _, attempt = setup_running(client, sql)
    resp = client.post(
        f"/v1/trials/{trial_id}/upload-url",
        json={"attempt": attempt, "name": name, "size_bytes": 4},
        headers=auth,
    )
    assert resp.status_code == 422
    assert error_code(resp) == "validation_error"


# --------------------------------------------------------------------------- result


def test_result_stores_the_outcome_and_one_outbox_event(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    trial_id, auth, worker_id, attempt = setup_running(client, sql)
    artifact = f"trials/{trial_id}/{attempt}/train.log"
    headers = {**auth, "X-Request-ID": "req-a8-1"}

    resp = client.post(
        f"/v1/trials/{trial_id}/result", json=success(attempt, [artifact]), headers=headers
    )

    assert resp.status_code == 204, resp.text
    row = trial(sql, trial_id)
    assert row["status"] == "SUCCEEDED"
    assert row["metric"] == 0.25
    assert float(row["gpu_seconds"]) == 12.5
    assert row["artifacts"] == [artifact]
    assert row["bundle"]["code_sha256"] == "a" * 64
    assert row["lease_expires_at"] is None
    assert row["finished_at"] is not None

    events = sql.execute(
        "select * from outbox where envelope->>'trial_id' = %s", (str(trial_id),)
    ).fetchall()
    assert len(events) == 1
    env = events[0]["envelope"]
    assert events[0]["routing_key"] == "trial.finished"
    assert env["event_id"] == str(events[0]["event_id"])
    assert env["type"] == "trial.finished"
    assert env["request_id"] == "req-a8-1"
    assert env["team_id"] == str(row["team_id"])
    assert env["study_id"] == str(row["study_id"])
    assert env["attempt"] == attempt
    assert env["payload"]["status"] == "SUCCEEDED"
    assert env["payload"]["worker_id"] == worker_id


def test_result_retry_is_idempotent(client: TestClient, sql: psycopg.Connection[Any]) -> None:
    trial_id, auth, _, attempt = setup_running(client, sql)
    first = client.post(f"/v1/trials/{trial_id}/result", json=success(attempt), headers=auth)
    assert first.status_code == 204
    finished_at = trial(sql, trial_id)["finished_at"]

    again = client.post(
        f"/v1/trials/{trial_id}/result", json=success(attempt, metric=0.9), headers=auth
    )

    assert again.status_code == 204
    row = trial(sql, trial_id)
    assert (row["metric"], row["finished_at"]) == (0.25, finished_at)  # first report wins
    count = sql.execute(
        "select count(*) as n from outbox where envelope->>'trial_id' = %s", (str(trial_id),)
    ).fetchone()
    assert count is not None and count["n"] == 1


def test_failed_result_is_stored(client: TestClient, sql: psycopg.Connection[Any]) -> None:
    trial_id, auth, _, attempt = setup_running(client, sql)
    resp = client.post(
        f"/v1/trials/{trial_id}/result",
        json={"attempt": attempt, "status": "FAILED", "error": "boom", "gpu_seconds": 0},
        headers=auth,
    )
    assert resp.status_code == 204
    row = trial(sql, trial_id)
    assert (row["status"], row["error"], row["metric"], row["bundle"]) == (
        "FAILED",
        "boom",
        None,
        None,
    )


@pytest.mark.parametrize(
    "artifact",
    [
        "trials/{other}/{attempt}/a.log",
        "trials/{trial}/{old}/a.log",
        "trials/{trial}/{attempt}/../x",
        "trials/{trial}/{attempt}/",
        "/etc/passwd",
    ],
)
def test_result_rejects_artifacts_not_from_this_attempt(
    client: TestClient, sql: psycopg.Connection[Any], artifact: str
) -> None:
    trial_id, auth, _, attempt = setup_running(client, sql)
    path = artifact.format(other=uuid.uuid4(), trial=trial_id, attempt=attempt, old=attempt + 5)
    resp = client.post(f"/v1/trials/{trial_id}/result", json=success(attempt, [path]), headers=auth)
    assert resp.status_code == 422
    assert error_code(resp) == "validation_error"
    assert trial(sql, trial_id)["status"] == "RUNNING"


def test_result_rejects_a_non_finite_metric(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    trial_id, auth, _, attempt = setup_running(client, sql)
    raw = json.dumps({**success(attempt), "metric": float("nan")})  # json allows NaN
    resp = client.post(
        f"/v1/trials/{trial_id}/result",
        content=raw,
        headers={**auth, "Content-Type": "application/json"},
    )
    assert resp.status_code == 422
    assert trial(sql, trial_id)["status"] == "RUNNING"


def test_full_worker_flow_twice_on_one_worker(
    client: TestClient, sql: psycopg.Connection[Any]
) -> None:
    """Register, claim, heartbeat, upload, result; then the next trial."""
    team_id, enrol = new_team(sql)
    worker_id, auth = register(client, enrol)
    study_id = new_study(sql, team_id)
    ids = [queue_trial(sql, team_id, study_id) for _ in range(2)]

    for expected in ids:
        assigned = claim(client, auth).json()
        assert assigned["trial_id"] == str(expected)
        tid, attempt = assigned["trial_id"], assigned["attempt"]
        hb = client.post(f"/v1/trials/{tid}/heartbeat", json={"attempt": attempt}, headers=auth)
        assert hb.status_code == 200
        up = client.post(
            f"/v1/trials/{tid}/upload-url",
            json={"attempt": attempt, "name": "train.log", "size_bytes": 2},
            headers=auth,
        ).json()
        assert client.put(up["url"], content=b"ok").status_code == 200
        done = client.post(
            f"/v1/trials/{tid}/result", json=success(attempt, [up["path"]]), headers=auth
        )
        assert done.status_code == 204
    assert claim(client, auth).status_code == 204
    statuses = {trial(sql, t)["status"] for t in ids}
    assert statuses == {"SUCCEEDED"}
    assert worker_id
