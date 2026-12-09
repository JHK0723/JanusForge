"""Mock of the worker API in Contract.md section 6.

It answers every worker endpoint with fixed data and has fixed rules for the
error cases, so the worker can be built and unit-tested against it. It keeps no
state. The rules are listed in docs/api/README.md.

Run it with ``python -m Backend.mock`` (port 8000).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Query, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from Backend.api.errors import ApiError, error_responses, install_error_handlers
from Backend.api.request_id import RequestIdMiddleware
from Backend.api.worker_schemas import (
    ClaimRequest,
    CodeRef,
    DatasetRef,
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

API_TITLE = "JanusForge API"
API_VERSION = "1.0.0"

# Fixed values. The worker's tests can rely on them.
ENROLMENT_TOKEN = "mock-enrolment-token"
WORKER_TOKEN = "mock-worker-token"
WORKER_ID = UUID("11111111-1111-4111-8111-111111111111")
TRIAL_ID = UUID("22222222-2222-4222-8222-222222222222")
STUDY_ID = UUID("33333333-3333-4333-8333-333333333333")
LEASE_LOST_TRIAL_ID = UUID("44444444-4444-4444-8444-444444444444")
CURRENT_ATTEMPT = 2
LEASE_SECONDS = 60
UPLOAD_URL_SECONDS = 300
MAX_WAIT_SECONDS = 60


bearer_scheme = HTTPBearer(
    auto_error=False, description="Enrolment token for register, worker token otherwise"
)
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)]


def _check_token(
    credentials: HTTPAuthorizationCredentials | None, expected: str, kind: str
) -> None:
    if credentials is None:
        raise ApiError(401, "unauthorized", "missing bearer token")
    if credentials.credentials != expected:
        raise ApiError(401, "unauthorized", f"invalid {kind} token")


def require_enrolment_token(credentials: Credentials) -> None:
    _check_token(credentials, ENROLMENT_TOKEN, "enrolment")


def require_worker_token(credentials: Credentials) -> None:
    _check_token(credentials, WORKER_TOKEN, "worker")


def _lease_expiry() -> datetime:
    return datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=LEASE_SECONDS)


def _check_fencing(trial_id: UUID, attempt: int) -> None:
    """Fixed fencing rules standing in for the real lease check."""
    if trial_id == LEASE_LOST_TRIAL_ID:
        raise ApiError(409, "lease_lost", "lease expired and the trial was requeued")
    if trial_id != TRIAL_ID:
        raise ApiError(404, "not_found", "trial not found")
    if attempt != CURRENT_ATTEMPT:
        raise ApiError(409, "stale_attempt", f"attempt {attempt} is not the current attempt")


def fixed_assignment() -> TrialAssignment:
    return TrialAssignment(
        trial_id=TRIAL_ID,
        attempt=CURRENT_ATTEMPT,
        lease_expires_at=_lease_expiry(),
        study_id=STUDY_ID,
        params={"lr": 0.01, "batch_size": 32},
        seed=42,
        code_ref=CodeRef(kind="storage", path=f"studies/{STUDY_ID}/code.zip"),
        dataset_ref=DatasetRef(kind="url", url="https://example.com/datasets/sample.csv"),
        requirements=Requirements(min_vram_gb=0, min_ram_gb=1, requires_gpu=False),
        image="janusforge/python-cpu:3.12",
        limits=Limits(cpus=2, memory_gb=4, timeout_s=3600),
    )


workers = APIRouter(prefix="/v1/workers", tags=["worker"])
trials = APIRouter(prefix="/v1/trials", tags=["worker"])


@workers.post(
    "/register",
    response_model=RegisterResponse,
    dependencies=[Depends(require_enrolment_token)],
    responses=error_responses(401, 422),
    summary="Register a worker with a team enrolment token",
)
def register_worker(body: RegisterRequest) -> RegisterResponse:
    return RegisterResponse(worker_id=WORKER_ID, worker_token=WORKER_TOKEN)


@workers.post(
    "/heartbeat",
    status_code=204,
    response_class=Response,
    dependencies=[Depends(require_worker_token)],
    responses=error_responses(401, 403, 422),
    summary="Report that the worker is alive and how many slots are free",
)
def worker_heartbeat(body: WorkerHeartbeatRequest) -> Response:
    if body.worker_id != WORKER_ID:
        raise ApiError(403, "forbidden", "worker_id does not match the worker token")
    return Response(status_code=204)


@trials.post(
    "/claim",
    response_model=TrialAssignment,
    dependencies=[Depends(require_worker_token)],
    responses={
        204: {"description": "Nothing fits before `wait` expires"},
        **error_responses(401, 422),
    },
    summary="Claim the next trial that fits, long-polling up to `wait` seconds",
)
def claim_trial(
    body: ClaimRequest,
    wait: Annotated[int, Query(ge=0, le=MAX_WAIT_SECONDS)] = 0,
) -> TrialAssignment | Response:
    # The mock never blocks: with no free slot it answers 204 at once.
    if body.slots_free < 1:
        return Response(status_code=204)
    return fixed_assignment()


@trials.post(
    "/{trial_id}/heartbeat",
    response_model=TrialHeartbeatResponse,
    dependencies=[Depends(require_worker_token)],
    responses=error_responses(401, 404, 409, 422),
    summary="Extend the lease of a running trial",
)
def trial_heartbeat(trial_id: UUID, body: TrialHeartbeatRequest) -> TrialHeartbeatResponse:
    _check_fencing(trial_id, body.attempt)
    return TrialHeartbeatResponse(lease_expires_at=_lease_expiry())


@trials.post(
    "/{trial_id}/upload-url",
    response_model=UploadUrlResponse,
    dependencies=[Depends(require_worker_token)],
    responses=error_responses(401, 404, 409, 422),
    summary="Get a short-lived signed URL to upload one artifact",
)
def upload_url(trial_id: UUID, body: UploadUrlRequest, request: Request) -> UploadUrlResponse:
    _check_fencing(trial_id, body.attempt)
    path = f"trials/{trial_id}/{body.attempt}/{body.name}"
    base = str(request.base_url).rstrip("/")
    return UploadUrlResponse(
        url=f"{base}/mock-storage/{path}?token=mock-signature",
        path=path,
        expires_at=datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=UPLOAD_URL_SECONDS),
    )


@trials.post(
    "/{trial_id}/result",
    status_code=204,
    response_class=Response,
    dependencies=[Depends(require_worker_token)],
    responses=error_responses(401, 404, 409, 422),
    summary="Report the outcome of a trial attempt",
)
def trial_result(trial_id: UUID, body: ResultRequest) -> Response:
    _check_fencing(trial_id, body.attempt)
    return Response(status_code=204)


def create_app() -> FastAPI:
    app = FastAPI(
        title=API_TITLE,
        version=API_VERSION,
        description="JanusForge control plane API. Contract: docs/Contract.md.",
    )
    app.add_middleware(RequestIdMiddleware)
    install_error_handlers(app)
    app.include_router(workers)
    app.include_router(trials)

    @app.put("/mock-storage/{path:path}", status_code=200, include_in_schema=False)
    async def mock_storage_put(path: str, request: Request) -> dict[str, int]:
        """Stands in for signed-URL storage: accepts the upload and discards it."""
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
        return {"size_bytes": size}

    return app


app = create_app()
