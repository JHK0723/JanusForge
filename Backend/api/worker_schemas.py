"""Request and response models of the worker API (Contract.md sections 6 and 10).

These models are the single definition of the worker contract. The mock server
(Backend/mock) and the real API (task A8) both use them, so docs/api/openapi.json
stays the same when the real endpoints replace the mock.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

MAX_ARTIFACT_MB = 50
MAX_ARTIFACT_BYTES = MAX_ARTIFACT_MB * 1024 * 1024


class Gpu(BaseModel):
    index: int = Field(ge=0)
    name: str
    vram_gb: float = Field(ge=0)


class Hardware(BaseModel):
    cpu_cores: int = Field(ge=1)
    ram_gb: float = Field(ge=0)
    gpus: list[Gpu] = Field(default_factory=list)


class RegisterRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    hardware: Hardware
    slots: int = Field(ge=1)
    labels: dict[str, str] = Field(default_factory=dict)


class RegisterResponse(BaseModel):
    worker_id: UUID
    worker_token: str


class WorkerHeartbeatRequest(BaseModel):
    worker_id: UUID
    slots_free: int = Field(ge=0)
    hardware: Hardware | None = None


class ClaimRequest(BaseModel):
    slots_free: int = Field(ge=0)


class CodeRef(BaseModel):
    kind: Literal["storage"]
    path: str


class DatasetRef(BaseModel):
    kind: Literal["url"]
    url: str


class Requirements(BaseModel):
    min_vram_gb: float = Field(default=0, ge=0)
    min_ram_gb: float = Field(default=0, ge=0)
    requires_gpu: bool = False


class Limits(BaseModel):
    cpus: float = Field(gt=0)
    memory_gb: float = Field(gt=0)
    timeout_s: int = Field(gt=0)


class TrialAssignment(BaseModel):
    """Response of a successful claim."""

    trial_id: UUID
    attempt: int = Field(ge=1, description="Fencing token: send it on every call about this trial.")
    lease_expires_at: datetime
    study_id: UUID
    params: dict[str, Any]
    seed: int
    code_ref: CodeRef
    dataset_ref: DatasetRef
    requirements: Requirements
    image: str
    limits: Limits


class TrialHeartbeatRequest(BaseModel):
    attempt: int = Field(ge=1)


class TrialHeartbeatResponse(BaseModel):
    lease_expires_at: datetime


class UploadUrlRequest(BaseModel):
    attempt: int = Field(ge=1)
    name: str = Field(
        min_length=1,
        max_length=200,
        pattern=r"^[A-Za-z0-9._-]+$",
        description="Plain file name, no directories.",
    )
    size_bytes: int = Field(gt=0, le=MAX_ARTIFACT_BYTES)


class UploadUrlResponse(BaseModel):
    url: str
    path: str
    expires_at: datetime


class BundleHardware(BaseModel):
    cpu_cores: int = Field(ge=0)
    ram_gb: float = Field(ge=0)
    gpu: str | None = None


class Bundle(BaseModel):
    """Reproducibility bundle (Contract.md section 10)."""

    code_sha256: str
    image_digest: str
    dataset_sha256: str
    seed: int
    params: dict[str, Any]
    python_version: str
    libraries: dict[str, str]
    hardware: BundleHardware
    started_at: datetime
    finished_at: datetime


class ResultRequest(BaseModel):
    attempt: int = Field(ge=1)
    status: Literal["SUCCEEDED", "FAILED"]
    metric: float | None = None
    error: str | None = Field(default=None, max_length=10_000)
    bundle: Bundle | None = Field(default=None, description="Required when status is SUCCEEDED.")
    gpu_seconds: float = Field(ge=0)
    artifacts: list[str] = Field(
        default_factory=list, description="Storage paths returned by upload-url."
    )

    @model_validator(mode="after")
    def _check_outcome(self) -> ResultRequest:
        if self.status == "SUCCEEDED":
            if self.metric is None:
                raise ValueError("metric is required when status is SUCCEEDED")
            if self.bundle is None:
                raise ValueError("bundle is required when status is SUCCEEDED")
        if self.status == "FAILED" and not self.error:
            raise ValueError("error is required when status is FAILED")
        return self
