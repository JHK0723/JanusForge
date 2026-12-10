"""The real worker API (Contract.md section 6), backed by Postgres.

Every call about a trial is fenced: the worker sends the ``attempt`` it was
given at claim time, and the trial row is locked while it is checked.

- trial of another team, or unknown: ``404 not_found``
- ``attempt`` is not the trial's current attempt, or another worker holds it:
  ``409 stale_attempt`` (the trial was claimed again since)
- right attempt, but the trial is no longer RUNNING or its lease has expired:
  ``409 lease_lost`` (the reaper requeued it, or is about to)

A result for an attempt that was already stored is accepted again with 204 and
changes nothing, so a worker can safely retry it after a network error.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials
from psycopg import Connection
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from Backend.api.app_info import bearer_scheme
from Backend.api.errors import ApiError, error_responses
from Backend.api.request_id import get_request_id
from Backend.api.worker_schemas import (
    ClaimRequest,
    CodeRef,
    DatasetRef,
    Hardware,
    Limits,
    RegisterRequest,
    RegisterResponse,
    Requirements,
    ResultRequest,
    TrialAssignment,
    TrialHeartbeatRequest,
    TrialHeartbeatResponse,
    UploadUrlRequest,
    UploadUrlResponse,
    WorkerHeartbeatRequest,
)
from Backend.storage import ArtifactStore

LEASE_SECONDS = 60
MAX_WAIT_SECONDS = 60
MAX_ARTIFACTS_PER_RESULT = 100
_ARTIFACT_NAME = re.compile(r"^[A-Za-z0-9._-]{1,200}$")

Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)]


def token_hash(token: str) -> str:
    """sha256 hex of a token. Tokens themselves are never stored."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_worker_token() -> str:
    return "jfw_" + secrets.token_urlsafe(32)


@dataclass(frozen=True)
class WorkerIdentity:
    worker_id: UUID
    team_id: UUID


@dataclass
class WorkerApiState:
    pool: ConnectionPool[Connection[DictRow]]
    store: ArtifactStore
    lease_seconds: int = LEASE_SECONDS
    claim_poll_seconds: float = 1.0


def _state(request: Request) -> WorkerApiState:
    state: WorkerApiState = request.app.state.worker_api
    return state


def _bearer(credentials: HTTPAuthorizationCredentials | None) -> str:
    if credentials is None or not credentials.credentials:
        raise ApiError(401, "unauthorized", "missing bearer token")
    return credentials.credentials


def require_worker(request: Request, credentials: Credentials) -> WorkerIdentity:
    token = _bearer(credentials)
    with _state(request).pool.connection() as conn:
        row = conn.execute(
            "select id, team_id from workers where token_hash = %s and revoked_at is null",
            (token_hash(token),),
        ).fetchone()
    if row is None:
        raise ApiError(401, "unauthorized", "invalid worker token")
    return WorkerIdentity(worker_id=row["id"], team_id=row["team_id"])


Worker = Annotated[WorkerIdentity, Depends(require_worker)]


def _hardware_columns(hw: Hardware) -> dict[str, Any]:
    return {
        "hardware": Jsonb(hw.model_dump(mode="json")),
        "cpu_cores": hw.cpu_cores,
        "ram_gb": hw.ram_gb,
        "max_vram_gb": max((g.vram_gb for g in hw.gpus), default=0),
        "gpu_count": len(hw.gpus),
    }


def _lock_trial(conn: Connection[DictRow], trial_id: UUID, worker: WorkerIdentity) -> DictRow:
    row = conn.execute(
        """
        select id, team_id, study_id, status, attempt, worker_id,
               lease_expires_at is not null and lease_expires_at <= now() as lease_expired
        from trials where id = %s for update
        """,
        (trial_id,),
    ).fetchone()
    if row is None or row["team_id"] != worker.team_id:
        raise ApiError(404, "not_found", "trial not found")
    return row


def _check_attempt(row: DictRow, attempt: int, worker: WorkerIdentity) -> None:
    if attempt != row["attempt"]:
        raise ApiError(
            409,
            "stale_attempt",
            f"attempt {attempt} is not the current attempt of this trial",
        )
    # A requeue may clear worker_id; that case is lease_lost, checked by the caller.
    if row["worker_id"] is not None and row["worker_id"] != worker.worker_id:
        raise ApiError(409, "stale_attempt", "this attempt belongs to another worker")


def _check_running(row: DictRow, attempt: int, worker: WorkerIdentity) -> None:
    _check_attempt(row, attempt, worker)
    if row["status"] != "RUNNING":
        raise ApiError(409, "lease_lost", f"trial is no longer running (status {row['status']})")
    if row["lease_expired"]:
        raise ApiError(409, "lease_lost", "the lease has expired")


workers = APIRouter(prefix="/v1/workers", tags=["worker"])
trials = APIRouter(prefix="/v1/trials", tags=["worker"])


@workers.post(
    "/register",
    response_model=RegisterResponse,
    responses=error_responses(401, 422),
    summary="Register a worker with a team enrolment token",
)
def register_worker(
    body: RegisterRequest, request: Request, credentials: Credentials
) -> RegisterResponse:
    enrolment_token = _bearer(credentials)
    worker_token = new_worker_token()
    with _state(request).pool.connection() as conn:
        team = conn.execute(
            "select id from teams where enrolment_token_hash = %s",
            (token_hash(enrolment_token),),
        ).fetchone()
        if team is None:
            raise ApiError(401, "unauthorized", "invalid enrolment token")
        row = conn.execute(
            """
            insert into workers (team_id, name, hardware, labels, slots, slots_free,
                                 cpu_cores, ram_gb, max_vram_gb, gpu_count, token_hash,
                                 last_heartbeat_at)
            values (%(team_id)s, %(name)s, %(hardware)s, %(labels)s, %(slots)s, %(slots)s,
                    %(cpu_cores)s, %(ram_gb)s, %(max_vram_gb)s, %(gpu_count)s, %(token_hash)s,
                    now())
            returning id
            """,
            {
                "team_id": team["id"],
                "name": body.name,
                "labels": Jsonb(body.labels),
                "slots": body.slots,
                "token_hash": token_hash(worker_token),
                **_hardware_columns(body.hardware),
            },
        ).fetchone()
    assert row is not None
    return RegisterResponse(worker_id=row["id"], worker_token=worker_token)


@workers.post(
    "/heartbeat",
    status_code=204,
    response_class=Response,
    responses=error_responses(401, 403, 422),
    summary="Report that the worker is alive and how many slots are free",
)
def worker_heartbeat(body: WorkerHeartbeatRequest, request: Request, worker: Worker) -> Response:
    if body.worker_id != worker.worker_id:
        raise ApiError(403, "forbidden", "worker_id does not match the worker token")
    with _state(request).pool.connection() as conn:
        slots = conn.execute(
            "select slots from workers where id = %s for update", (worker.worker_id,)
        ).fetchone()
        assert slots is not None
        if body.slots_free > slots["slots"]:
            raise ApiError(
                422,
                "validation_error",
                f"slots_free: {body.slots_free} is more than the {slots['slots']} registered slots",
            )
        if body.hardware is None:
            conn.execute(
                "update workers set slots_free = %s, last_heartbeat_at = now() where id = %s",
                (body.slots_free, worker.worker_id),
            )
        else:
            conn.execute(
                """
                update workers
                set slots_free = %(slots_free)s, last_heartbeat_at = now(),
                    hardware = %(hardware)s, cpu_cores = %(cpu_cores)s, ram_gb = %(ram_gb)s,
                    max_vram_gb = %(max_vram_gb)s, gpu_count = %(gpu_count)s
                where id = %(id)s
                """,
                {
                    "slots_free": body.slots_free,
                    "id": worker.worker_id,
                    **_hardware_columns(body.hardware),
                },
            )
    return Response(status_code=204)


def _claim_once(state: WorkerApiState, worker: WorkerIdentity) -> TrialAssignment | None:
    with state.pool.connection() as conn:
        row = conn.execute(
            """
            select t.id, t.attempt, t.lease_expires_at, t.study_id, t.params, t.seed,
                   t.min_vram_gb, t.min_ram_gb, t.requires_gpu,
                   s.code_ref, s.dataset_ref, s.image, s.limits
            from claim_trial(%s, %s) t
            join studies s on s.id = t.study_id
            """,
            (worker.worker_id, state.lease_seconds),
        ).fetchone()
        if row is None:
            return None
        # Built inside the transaction: if the study's stored refs are invalid,
        # the claim rolls back instead of leaving a RUNNING trial nobody runs.
        return TrialAssignment(
            trial_id=row["id"],
            attempt=row["attempt"],
            lease_expires_at=row["lease_expires_at"],
            study_id=row["study_id"],
            params=row["params"],
            seed=row["seed"],
            code_ref=CodeRef.model_validate(row["code_ref"]),
            dataset_ref=DatasetRef.model_validate(row["dataset_ref"]),
            requirements=Requirements(
                min_vram_gb=float(row["min_vram_gb"]),
                min_ram_gb=float(row["min_ram_gb"]),
                requires_gpu=row["requires_gpu"],
            ),
            image=row["image"],
            limits=Limits.model_validate(row["limits"]),
        )


@trials.post(
    "/claim",
    response_model=TrialAssignment,
    responses={
        204: {"description": "Nothing fits before `wait` expires"},
        **error_responses(401, 422),
    },
    summary="Claim the next trial that fits, long-polling up to `wait` seconds",
)
async def claim_trial(
    body: ClaimRequest,
    request: Request,
    worker: Worker,
    wait: Annotated[int, Query(ge=0, le=MAX_WAIT_SECONDS)] = 0,
) -> TrialAssignment | Response:
    if body.slots_free < 1:
        return Response(status_code=204)
    state = _state(request)
    deadline = time.monotonic() + wait
    while True:
        assignment = await run_in_threadpool(_claim_once, state, worker)
        if assignment is not None:
            return assignment
        remaining = deadline - time.monotonic()
        if remaining <= 0 or await request.is_disconnected():
            return Response(status_code=204)
        await asyncio.sleep(min(state.claim_poll_seconds, remaining))


@trials.post(
    "/{trial_id}/heartbeat",
    response_model=TrialHeartbeatResponse,
    responses=error_responses(401, 404, 409, 422),
    summary="Extend the lease of a running trial",
)
def trial_heartbeat(
    trial_id: UUID, body: TrialHeartbeatRequest, request: Request, worker: Worker
) -> TrialHeartbeatResponse:
    state = _state(request)
    with state.pool.connection() as conn:
        row = _lock_trial(conn, trial_id, worker)
        _check_running(row, body.attempt, worker)
        updated = conn.execute(
            """
            update trials set lease_expires_at = now() + make_interval(secs => %s)
            where id = %s returning lease_expires_at
            """,
            (state.lease_seconds, trial_id),
        ).fetchone()
    assert updated is not None
    return TrialHeartbeatResponse(lease_expires_at=updated["lease_expires_at"])


def artifact_path(trial_id: UUID, attempt: int, name: str) -> str:
    return f"trials/{trial_id}/{attempt}/{name}"


@trials.post(
    "/{trial_id}/upload-url",
    response_model=UploadUrlResponse,
    responses=error_responses(401, 404, 409, 422),
    summary="Get a short-lived signed URL to upload one artifact",
)
def upload_url(
    trial_id: UUID, body: UploadUrlRequest, request: Request, worker: Worker
) -> UploadUrlResponse:
    if body.name in {".", ".."}:
        raise ApiError(422, "validation_error", "name: must be a plain file name")
    state = _state(request)
    with state.pool.connection() as conn:
        row = _lock_trial(conn, trial_id, worker)
        _check_running(row, body.attempt, worker)
    path = artifact_path(trial_id, body.attempt, body.name)
    url, expires_at = state.store.sign_upload(str(request.base_url), path, body.size_bytes)
    return UploadUrlResponse(url=url, path=path, expires_at=expires_at)


def _check_result_body(trial_id: UUID, body: ResultRequest) -> None:
    if body.metric is not None and not math.isfinite(body.metric):
        raise ApiError(422, "validation_error", "metric: must be a finite number")
    if not math.isfinite(body.gpu_seconds):
        raise ApiError(422, "validation_error", "gpu_seconds: must be a finite number")
    if len(body.artifacts) > MAX_ARTIFACTS_PER_RESULT:
        raise ApiError(
            422, "validation_error", f"artifacts: at most {MAX_ARTIFACTS_PER_RESULT} allowed"
        )
    prefix = artifact_path(trial_id, body.attempt, "")
    for path in body.artifacts:
        name = path.removeprefix(prefix)
        if name == path or not _ARTIFACT_NAME.match(name) or name in {".", ".."}:
            raise ApiError(
                422,
                "validation_error",
                f"artifacts: {path!r} is not a path returned by upload-url for this attempt",
            )


@trials.post(
    "/{trial_id}/result",
    status_code=204,
    response_class=Response,
    responses=error_responses(401, 404, 409, 422),
    summary="Report the outcome of a trial attempt",
)
def trial_result(trial_id: UUID, body: ResultRequest, request: Request, worker: Worker) -> Response:
    _check_result_body(trial_id, body)
    with _state(request).pool.connection() as conn:
        row = _lock_trial(conn, trial_id, worker)
        if row["status"] in ("SUCCEEDED", "FAILED"):
            # Already stored: a retry of the same attempt by the same worker is a
            # no-op (first report wins); anything else is fenced as usual.
            _check_attempt(row, body.attempt, worker)
            return Response(status_code=204)
        _check_running(row, body.attempt, worker)

        conn.execute(
            """
            update trials
            set status = %(status)s, metric = %(metric)s, error = %(error)s,
                bundle = %(bundle)s, gpu_seconds = %(gpu_seconds)s,
                artifacts = %(artifacts)s, finished_at = now(), lease_expires_at = null
            where id = %(id)s
            """,
            {
                "id": trial_id,
                "status": body.status,
                "metric": body.metric,
                "error": body.error,
                "bundle": Jsonb(body.bundle.model_dump(mode="json")) if body.bundle else None,
                "gpu_seconds": body.gpu_seconds,
                "artifacts": Jsonb(body.artifacts),
            },
        )
        event_id = uuid.uuid4()
        envelope = {
            "event_id": str(event_id),
            "type": "trial.finished",
            "occurred_at": datetime.now(UTC).isoformat(),
            "request_id": get_request_id(request),
            "team_id": str(row["team_id"]),
            "study_id": str(row["study_id"]),
            "trial_id": str(trial_id),
            "attempt": body.attempt,
            "payload": {
                "status": body.status,
                "metric": body.metric,
                "gpu_seconds": body.gpu_seconds,
                "worker_id": str(worker.worker_id),
            },
        }
        # Same transaction as the status change (CLAUDE.md hard rule 7).
        conn.execute(
            """
            insert into outbox (event_id, team_id, routing_key, envelope)
            values (%s, %s, 'trial.finished', %s)
            """,
            (event_id, row["team_id"], Jsonb(envelope)),
        )
    return Response(status_code=204)


def make_pool(database_url: str) -> ConnectionPool[Connection[DictRow]]:
    return ConnectionPool(
        database_url,
        connection_class=Connection[DictRow],
        kwargs={"row_factory": dict_row},
        min_size=1,
        max_size=10,
        open=False,
    )
