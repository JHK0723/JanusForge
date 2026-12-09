"""The mock answers every worker endpoint of Contract.md section 6 with the contract's shapes."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from Backend.api.worker_schemas import MAX_ARTIFACT_BYTES
from Backend.mock import worker_api as mock

WORKER = {"Authorization": f"Bearer {mock.WORKER_TOKEN}"}
ENROL = {"Authorization": f"Bearer {mock.ENROLMENT_TOKEN}"}
HARDWARE = {"cpu_cores": 8, "ram_gb": 32, "gpus": [{"index": 0, "name": "RTX 3060", "vram_gb": 12}]}
TRIAL = f"/v1/trials/{mock.TRIAL_ID}"


def bundle() -> dict[str, Any]:
    return {
        "code_sha256": "a" * 64,
        "image_digest": "sha256:" + "b" * 64,
        "dataset_sha256": "c" * 64,
        "seed": 42,
        "params": {"lr": 0.01},
        "python_version": "3.12.4",
        "libraries": {"numpy": "2.0.0"},
        "hardware": {"cpu_cores": 8, "ram_gb": 32, "gpu": "RTX 3060"},
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:10:00Z",
    }


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(mock.create_app()) as c:
        yield c


def assert_error(resp: Any, status: int, code: str) -> None:
    assert resp.status_code == status, resp.text
    body = resp.json()
    assert set(body) == {"error"}
    assert body["error"]["code"] == code
    assert body["error"]["message"]
    assert body["error"]["request_id"] == resp.headers["X-Request-ID"]


# --- register and worker heartbeat --------------------------------------------------


def test_register_returns_worker_id_and_token(client: TestClient) -> None:
    resp = client.post(
        "/v1/workers/register",
        json={"name": "lab-box", "hardware": HARDWARE, "slots": 2, "labels": {"site": "lab"}},
        headers=ENROL,
    )
    assert resp.status_code == 200
    assert resp.json() == {"worker_id": str(mock.WORKER_ID), "worker_token": mock.WORKER_TOKEN}


def test_register_rejects_wrong_enrolment_token(client: TestClient) -> None:
    resp = client.post(
        "/v1/workers/register",
        json={"name": "x", "hardware": HARDWARE, "slots": 1},
        headers={"Authorization": "Bearer nope"},
    )
    assert_error(resp, 401, "unauthorized")


def test_worker_heartbeat(client: TestClient) -> None:
    resp = client.post(
        "/v1/workers/heartbeat",
        json={"worker_id": str(mock.WORKER_ID), "slots_free": 1, "hardware": HARDWARE},
        headers=WORKER,
    )
    assert resp.status_code == 204
    assert resp.content == b""


def test_worker_heartbeat_for_another_worker_is_forbidden(client: TestClient) -> None:
    resp = client.post(
        "/v1/workers/heartbeat",
        json={"worker_id": str(mock.TRIAL_ID), "slots_free": 1},
        headers=WORKER,
    )
    assert_error(resp, 403, "forbidden")


# --- claim ----------------------------------------------------------------------------


def test_claim_returns_contract_assignment(client: TestClient) -> None:
    resp = client.post("/v1/trials/claim?wait=5", json={"slots_free": 1}, headers=WORKER)
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {
        "trial_id", "attempt", "lease_expires_at", "study_id", "params", "seed",
        "code_ref", "dataset_ref", "requirements", "image", "limits",
    }  # fmt: skip
    assert body["trial_id"] == str(mock.TRIAL_ID)
    assert body["attempt"] == mock.CURRENT_ATTEMPT
    assert body["lease_expires_at"].endswith("Z")
    assert body["code_ref"]["kind"] == "storage"
    assert body["dataset_ref"]["kind"] == "url"
    assert set(body["requirements"]) == {"min_vram_gb", "min_ram_gb", "requires_gpu"}
    assert set(body["limits"]) == {"cpus", "memory_gb", "timeout_s"}


def test_claim_with_no_free_slot_returns_204(client: TestClient) -> None:
    resp = client.post("/v1/trials/claim?wait=5", json={"slots_free": 0}, headers=WORKER)
    assert resp.status_code == 204
    assert resp.content == b""


def test_claim_wait_is_capped(client: TestClient) -> None:
    resp = client.post("/v1/trials/claim?wait=3600", json={"slots_free": 1}, headers=WORKER)
    assert_error(resp, 422, "validation_error")


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "x"}])
def test_worker_calls_need_the_worker_token(client: TestClient, headers: dict[str, str]) -> None:
    resp = client.post("/v1/trials/claim", json={"slots_free": 1}, headers=headers)
    assert_error(resp, 401, "unauthorized")


# --- fencing on trial calls ------------------------------------------------------------

TRIAL_CALLS: list[tuple[str, dict[str, Any]]] = [
    ("heartbeat", {}),
    ("upload-url", {"name": "loss.png", "size_bytes": 1024}),
    ("result", {"status": "FAILED", "error": "boom", "gpu_seconds": 0}),
]


@pytest.mark.parametrize(("call", "extra"), TRIAL_CALLS)
def test_old_attempt_is_stale(client: TestClient, call: str, extra: dict[str, Any]) -> None:
    resp = client.post(
        f"{TRIAL}/{call}", json={"attempt": mock.CURRENT_ATTEMPT - 1, **extra}, headers=WORKER
    )
    assert_error(resp, 409, "stale_attempt")


@pytest.mark.parametrize(("call", "extra"), TRIAL_CALLS)
def test_requeued_trial_is_lease_lost(client: TestClient, call: str, extra: dict[str, Any]) -> None:
    resp = client.post(
        f"/v1/trials/{mock.LEASE_LOST_TRIAL_ID}/{call}",
        json={"attempt": mock.CURRENT_ATTEMPT, **extra},
        headers=WORKER,
    )
    assert_error(resp, 409, "lease_lost")


@pytest.mark.parametrize(("call", "extra"), TRIAL_CALLS)
def test_unknown_trial_is_not_found(client: TestClient, call: str, extra: dict[str, Any]) -> None:
    resp = client.post(
        f"/v1/trials/{mock.STUDY_ID}/{call}",
        json={"attempt": mock.CURRENT_ATTEMPT, **extra},
        headers=WORKER,
    )
    assert_error(resp, 404, "not_found")


# --- trial heartbeat, upload URL, result -------------------------------------------------


def test_trial_heartbeat_extends_lease(client: TestClient) -> None:
    resp = client.post(f"{TRIAL}/heartbeat", json={"attempt": mock.CURRENT_ATTEMPT}, headers=WORKER)
    assert resp.status_code == 200
    assert set(resp.json()) == {"lease_expires_at"}


def test_upload_url_and_mock_storage(client: TestClient) -> None:
    resp = client.post(
        f"{TRIAL}/upload-url",
        json={"attempt": mock.CURRENT_ATTEMPT, "name": "loss.png", "size_bytes": 5},
        headers=WORKER,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"url", "path", "expires_at"}
    assert body["path"] == f"trials/{mock.TRIAL_ID}/{mock.CURRENT_ATTEMPT}/loss.png"

    put = client.put(body["url"], content=b"12345")
    assert put.status_code == 200
    assert put.json() == {"size_bytes": 5}


@pytest.mark.parametrize(
    "extra",
    [
        {"name": "big.log", "size_bytes": MAX_ARTIFACT_BYTES + 1},
        {"name": "../escape.txt", "size_bytes": 10},
        {"name": "dir/file.txt", "size_bytes": 10},
    ],
)
def test_upload_url_rejects_bad_requests(client: TestClient, extra: dict[str, Any]) -> None:
    resp = client.post(
        f"{TRIAL}/upload-url", json={"attempt": mock.CURRENT_ATTEMPT, **extra}, headers=WORKER
    )
    assert_error(resp, 422, "validation_error")


def test_result_succeeded(client: TestClient) -> None:
    resp = client.post(
        f"{TRIAL}/result",
        json={
            "attempt": mock.CURRENT_ATTEMPT,
            "status": "SUCCEEDED",
            "metric": 0.93,
            "bundle": bundle(),
            "gpu_seconds": 120.5,
            "artifacts": [f"trials/{mock.TRIAL_ID}/{mock.CURRENT_ATTEMPT}/loss.png"],
        },
        headers=WORKER,
    )
    assert resp.status_code == 204


@pytest.mark.parametrize(
    "body",
    [
        {"status": "SUCCEEDED", "bundle": None, "metric": 1.0},  # no bundle
        {"status": "SUCCEEDED", "metric": None},  # no metric
        {"status": "FAILED"},  # no error message
        {"status": "RUNNING", "error": "x"},  # workers never set other statuses
    ],
)
def test_result_rejects_incomplete_outcomes(client: TestClient, body: dict[str, Any]) -> None:
    payload = {"attempt": mock.CURRENT_ATTEMPT, "gpu_seconds": 0, "bundle": bundle(), **body}
    resp = client.post(f"{TRIAL}/result", json=payload, headers=WORKER)
    assert_error(resp, 422, "validation_error")


# --- request IDs --------------------------------------------------------------------


def test_request_id_is_echoed(client: TestClient) -> None:
    resp = client.post(
        "/v1/trials/claim",
        json={"slots_free": 1},
        headers={**WORKER, "X-Request-ID": "req-123"},
    )
    assert resp.headers["X-Request-ID"] == "req-123"


def test_request_id_is_generated_when_missing_or_malformed(client: TestClient) -> None:
    resp = client.post(
        "/v1/trials/claim",
        json={"slots_free": 1},
        headers={**WORKER, "X-Request-ID": "bad id\twith spaces"},
    )
    generated = resp.headers["X-Request-ID"]
    assert generated and generated != "bad id\twith spaces"


def test_unknown_route_uses_error_envelope(client: TestClient) -> None:
    assert_error(client.get("/v1/nope", headers=WORKER), 404, "not_found")
