"""Request and response models of the study API (Contract.md sections 7 and 8)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from Backend.api.worker_schemas import CodeRef, DatasetRef, Limits, Requirements

DEFAULT_LIMITS = Limits(cpus=2, memory_gb=4, timeout_s=3600)
MAX_TRIALS_PER_STUDY = 10_000


class UploadCodeRef(BaseModel):
    """Training code uploaded before the study is created."""

    kind: Literal["upload"]
    upload_id: UUID


class StrategyIn(BaseModel):
    type: Literal["random", "tpe", "llm"]
    config: dict[str, Any] = Field(default_factory=dict)


class Caps(BaseModel):
    max_trials: int = Field(ge=1, le=MAX_TRIALS_PER_STUDY)
    max_gpu_hours: float = Field(gt=0, le=100_000)
    max_llm_tokens: int = Field(default=0, ge=0)


class Tolerance(BaseModel):
    mode: Literal["relative", "absolute"] = "relative"
    value: float = Field(default=0.02, ge=0, le=1_000_000)


class StudyCreate(BaseModel):
    """Body of POST /v1/studies (Contract.md section 8)."""

    name: str = Field(min_length=1, max_length=200)
    code_ref: UploadCodeRef
    dataset_ref: DatasetRef
    direction: Literal["minimize", "maximize"]
    search_space: dict[str, dict[str, Any]] = Field(
        description="Parameter name to spec; meaning owned by Backend/search (Person B)."
    )
    strategy: StrategyIn
    caps: Caps
    requirements: Requirements = Field(default_factory=Requirements)
    reproduce_tolerance: Tolerance = Field(default_factory=Tolerance)
    image: str | None = Field(
        default=None,
        description="A curated sandbox image. Default: the CPU or GPU image per requirements.",
    )
    limits: Limits = Field(default=DEFAULT_LIMITS, description="Per-trial container limits.")
    seed: int | None = Field(
        default=None,
        ge=0,
        le=2**31 - 1,
        description="Seed for the strategy. Default: a random seed, stored with the study.",
    )


class TrialCounts(BaseModel):
    queued: int = 0
    running: int = 0
    succeeded: int = 0
    failed: int = 0
    cancelled: int = 0


class Study(BaseModel):
    id: UUID
    name: str
    status: Literal["ACTIVE", "STOPPED_AT_CAP", "COMPLETED", "CANCELLED", "FAILED"]
    stop_reason: str | None
    code_ref: CodeRef
    dataset_ref: DatasetRef
    direction: Literal["minimize", "maximize"]
    search_space: dict[str, dict[str, Any]]
    strategy_type: Literal["random", "tpe", "llm"]
    strategy_config: dict[str, Any]
    caps: Caps
    requirements: Requirements
    reproduce_tolerance: Tolerance
    image: str
    limits: Limits
    seed: int
    created_by: UUID
    created_at: datetime
    finished_at: datetime | None
    trial_counts: TrialCounts
    best_metric: float | None = Field(
        description="Best metric of a SUCCEEDED trial, by the study's direction."
    )


class StudyList(BaseModel):
    items: list[Study]
    next_cursor: str | None
