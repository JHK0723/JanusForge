"""Study API (A12): create, list and read studies (Contract.md sections 7 and 8).

Every query is scoped to the caller's team. Creating a study stores it and
proposes its first trials in one transaction, so a study is never visible
without the trials it starts with.
"""

from __future__ import annotations

import base64
import binascii
import json
import secrets
from datetime import datetime
from typing import Annotated, Any
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Query, Request
from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

from Backend.api.errors import ApiError, error_responses
from Backend.api.request_id import get_request_id
from Backend.api.researcher_auth import CallerDep
from Backend.api.study_schemas import (
    Caps,
    Study,
    StudyCreate,
    StudyList,
    Tolerance,
    TrialCounts,
)
from Backend.api.worker_schemas import CodeRef, DatasetRef, Limits, Requirements
from Backend.search import validate_search_space
from Backend.studies.proposals import ProposalError, top_up_trials
from sandbox.images import CURATED_IMAGES

DEFAULT_CPU_IMAGE = "janusforge/python-cpu:3.12"
DEFAULT_GPU_IMAGE = "janusforge/python-gpu:3.12"
AVAILABLE_STRATEGIES = frozenset({"random"})  # tpe and llm arrive with B12 and B13
MAX_LIMITS = Limits(cpus=64, memory_gb=512, timeout_s=24 * 3600)
MAX_PARAMS = 64
MAX_PARAM_NAME = 100
MAX_CHOICES = 1000
MAX_MAGNITUDE = 1e15
MAX_DEFINITION_BYTES = 64 * 1024
MAX_URL = 2048
DEFAULT_PAGE = 50
MAX_PAGE = 200

studies = APIRouter(prefix="/v1/studies", tags=["studies"])


def upload_storage_path(team_id: UUID, upload_id: UUID) -> str:
    """Where an uploaded code archive lives. Scoped to the team, so another
    team's upload_id can never be referenced. The upload endpoint is A17."""
    return f"teams/{team_id}/uploads/{upload_id}/code.zip"


def _reject(message: str) -> ApiError:
    return ApiError(422, "validation_error", message)


def _check_sizes(body: StudyCreate) -> None:
    """Keep stored studies small: there is no gateway body limit yet (A14)."""
    if len(body.search_space) > MAX_PARAMS:
        raise _reject(f"search_space: at most {MAX_PARAMS} parameters")
    for name, spec in body.search_space.items():
        if len(name) > MAX_PARAM_NAME:
            raise _reject(f"search_space: parameter names are at most {MAX_PARAM_NAME} characters")
        choices = spec.get("choices")
        if isinstance(choices, list) and len(choices) > MAX_CHOICES:
            raise _reject(f"search_space.{name}: at most {MAX_CHOICES} choices")
        for key in ("low", "high", "step"):
            value = spec.get(key)
            if (
                isinstance(value, int | float)
                and not isinstance(value, bool)
                and (abs(value) > MAX_MAGNITUDE)
            ):
                raise _reject(f"search_space.{name}.{key}: magnitude above {MAX_MAGNITUDE:g}")
    try:
        size = len(json.dumps(body.search_space, allow_nan=False)) + len(
            json.dumps(body.strategy.config, allow_nan=False)
        )
    except ValueError as exc:
        raise _reject("search_space and strategy.config must be finite JSON") from exc
    if size > MAX_DEFINITION_BYTES:
        raise _reject(
            f"search_space and strategy.config together are at most {MAX_DEFINITION_BYTES} bytes"
        )
    url = urlsplit(body.dataset_ref.url)
    if len(body.dataset_ref.url) > MAX_URL or url.scheme != "https" or not url.hostname:
        raise _reject(f"dataset_ref.url: an https URL of at most {MAX_URL} characters")


def _check_create(body: StudyCreate) -> str:
    """Checks beyond the models. Returns the image to use."""
    _check_sizes(body)
    try:
        validate_search_space(body.search_space)
    except ValueError as exc:
        raise _reject(f"search_space: {exc}") from exc
    if body.strategy.type not in AVAILABLE_STRATEGIES:
        raise _reject(f"strategy.type: {body.strategy.type!r} is not available yet")
    if body.caps.max_llm_tokens and body.strategy.type != "llm":
        raise _reject("caps.max_llm_tokens: only the llm strategy uses tokens")
    if (
        body.limits.cpus > MAX_LIMITS.cpus
        or body.limits.memory_gb > MAX_LIMITS.memory_gb
        or body.limits.timeout_s > MAX_LIMITS.timeout_s
    ):
        raise _reject(
            f"limits: at most {MAX_LIMITS.cpus:g} cpus, {MAX_LIMITS.memory_gb:g} GB and "
            f"{MAX_LIMITS.timeout_s} s per trial"
        )
    needs_gpu = body.requirements.requires_gpu or body.requirements.min_vram_gb > 0
    image = body.image or (DEFAULT_GPU_IMAGE if needs_gpu else DEFAULT_CPU_IMAGE)
    if image not in CURATED_IMAGES:
        raise _reject(f"image: {image!r} is not a curated sandbox image")
    return image


def _counts(conn: Connection[DictRow], study_ids: list[UUID]) -> dict[UUID, dict[str, Any]]:
    rows = conn.execute(
        """
        select t.study_id,
               count(*) filter (where t.status = 'QUEUED')    as queued,
               count(*) filter (where t.status = 'RUNNING')   as running,
               count(*) filter (where t.status = 'SUCCEEDED') as succeeded,
               count(*) filter (where t.status = 'FAILED')    as failed,
               count(*) filter (where t.status = 'CANCELLED') as cancelled,
               case when s.direction = 'maximize'
                    then max(t.metric) filter (where t.status = 'SUCCEEDED'
                                               and t.metric <> 'NaN'::float8)
                    else min(t.metric) filter (where t.status = 'SUCCEEDED'
                                               and t.metric <> 'NaN'::float8)
               end as best_metric
        from trials t join studies s on s.id = t.study_id
        where t.study_id = any(%s)
        group by t.study_id, s.direction
        """,
        (study_ids,),
    ).fetchall()
    return {r["study_id"]: r for r in rows}


def _to_study(row: DictRow, counts: dict[str, Any] | None) -> Study:
    counts = counts or {}
    best = counts.get("best_metric")
    return Study(
        id=row["id"],
        name=row["name"],
        status=row["status"],
        stop_reason=row["stop_reason"],
        code_ref=CodeRef.model_validate(row["code_ref"]),
        dataset_ref=DatasetRef.model_validate(row["dataset_ref"]),
        direction=row["direction"],
        search_space=row["search_space"],
        strategy_type=row["strategy_type"],
        strategy_config=row["strategy_config"],
        caps=Caps(
            max_trials=row["max_trials"],
            max_gpu_hours=float(row["max_gpu_hours"]),
            max_llm_tokens=row["max_llm_tokens"],
        ),
        requirements=Requirements(
            min_vram_gb=float(row["min_vram_gb"]),
            min_ram_gb=float(row["min_ram_gb"]),
            requires_gpu=row["requires_gpu"],
        ),
        reproduce_tolerance=Tolerance.model_validate(row["reproduce_tolerance"]),
        image=row["image"],
        limits=Limits.model_validate(row["limits"]),
        seed=row["seed"],
        created_by=row["created_by"],
        created_at=row["created_at"],
        finished_at=row["finished_at"],
        trial_counts=TrialCounts(**{k: counts.get(k, 0) for k in TrialCounts.model_fields}),
        best_metric=float(best) if best is not None else None,
    )


def _encode_cursor(created_at: datetime, study_id: UUID) -> str:
    raw = json.dumps([created_at.isoformat(), str(study_id)]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        created_at, study_id = json.loads(raw)
        when = datetime.fromisoformat(created_at)
        if when.tzinfo is None:
            raise ValueError("cursor time has no timezone")
        return when, UUID(study_id)
    except (binascii.Error, ValueError, TypeError) as exc:
        raise _reject("cursor: not a cursor returned by this API") from exc


@studies.post(
    "",
    status_code=201,
    response_model=Study,
    responses=error_responses(401, 403, 422),
    summary="Create a study and queue its first trials",
)
def create_study(body: StudyCreate, request: Request, caller: CallerDep) -> Study:
    image = _check_create(body)
    seed = body.seed if body.seed is not None else secrets.randbelow(2**31)
    code_ref = {
        "kind": "storage",
        "path": upload_storage_path(caller.team_id, body.code_ref.upload_id),
    }
    with request.app.state.worker_api.pool.connection() as conn:
        row = conn.execute(
            """
            insert into studies (team_id, created_by, name, code_ref, dataset_ref, direction,
                                 search_space, strategy_type, strategy_config, seed,
                                 max_trials, max_gpu_hours, max_llm_tokens,
                                 min_vram_gb, min_ram_gb, requires_gpu, image, limits,
                                 reproduce_tolerance)
            values (%(team_id)s, %(created_by)s, %(name)s, %(code_ref)s, %(dataset_ref)s,
                    %(direction)s, %(search_space)s, %(strategy_type)s, %(strategy_config)s,
                    %(seed)s, %(max_trials)s, %(max_gpu_hours)s, %(max_llm_tokens)s,
                    %(min_vram_gb)s, %(min_ram_gb)s, %(requires_gpu)s, %(image)s, %(limits)s,
                    %(reproduce_tolerance)s)
            returning id
            """,
            {
                "team_id": caller.team_id,
                "created_by": caller.user_id,
                "name": body.name,
                "code_ref": Jsonb(code_ref),
                "dataset_ref": Jsonb(body.dataset_ref.model_dump(mode="json")),
                "direction": body.direction,
                "search_space": Jsonb(body.search_space),
                "strategy_type": body.strategy.type,
                "strategy_config": Jsonb(body.strategy.config),
                "seed": seed,
                "max_trials": body.caps.max_trials,
                "max_gpu_hours": body.caps.max_gpu_hours,
                "max_llm_tokens": body.caps.max_llm_tokens,
                "min_vram_gb": body.requirements.min_vram_gb,
                "min_ram_gb": body.requirements.min_ram_gb,
                "requires_gpu": body.requirements.requires_gpu,
                "image": image,
                "limits": Jsonb(body.limits.model_dump(mode="json")),
                "reproduce_tolerance": Jsonb(body.reproduce_tolerance.model_dump(mode="json")),
            },
        ).fetchone()
        assert row is not None
        try:
            top_up_trials(conn, row["id"], request_id=get_request_id(request))
        except (OverflowError, ProposalError) as exc:
            # The strategy cannot sample this space: refuse the study (rolled back).
            raise _reject(f"search_space: the strategy cannot propose from it ({exc})") from exc
        stored = conn.execute("select * from studies where id = %s", (row["id"],)).fetchone()
        assert stored is not None
        return _to_study(stored, _counts(conn, [row["id"]]).get(row["id"]))


@studies.get(
    "",
    response_model=StudyList,
    responses=error_responses(401, 403, 422),
    summary="List the team's studies, newest first",
)
def list_studies(
    request: Request,
    caller: CallerDep,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = DEFAULT_PAGE,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
) -> StudyList:
    after = _decode_cursor(cursor) if cursor else None
    with request.app.state.worker_api.pool.connection() as conn:
        rows = conn.execute(
            """
            select * from studies
            where team_id = %(team_id)s
              and (%(after_at)s::timestamptz is null
                   or (created_at, id) < (%(after_at)s::timestamptz, %(after_id)s::uuid))
            order by created_at desc, id desc
            limit %(limit)s
            """,
            {
                "team_id": caller.team_id,
                "after_at": after[0] if after else None,
                "after_id": after[1] if after else None,
                "limit": limit + 1,
            },
        ).fetchall()
        page = rows[:limit]
        counts = _counts(conn, [r["id"] for r in page]) if page else {}
    next_cursor = (
        _encode_cursor(page[-1]["created_at"], page[-1]["id"]) if len(rows) > limit else None
    )
    return StudyList(
        items=[_to_study(r, counts.get(r["id"])) for r in page], next_cursor=next_cursor
    )


@studies.get(
    "/{study_id}",
    response_model=Study,
    responses=error_responses(401, 403, 404, 422),
    summary="Read one study of the team",
)
def get_study(study_id: UUID, request: Request, caller: CallerDep) -> Study:
    with request.app.state.worker_api.pool.connection() as conn:
        row = conn.execute(
            "select * from studies where id = %s and team_id = %s", (study_id, caller.team_id)
        ).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "study not found")
        return _to_study(row, _counts(conn, [study_id]).get(study_id))
