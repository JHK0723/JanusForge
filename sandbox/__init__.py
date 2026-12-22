"""Docker sandbox runner for executing untrusted trial code safely."""

from __future__ import annotations

from sandbox.images import CURATED_IMAGES, validate_image
from sandbox.runner import (
    build_docker_command,
    inspect_image_digest,
    inspect_runtime_metadata,
    is_docker_available,
    run_in_sandbox,
)
from sandbox.types import RunLimits, RunResult, RunSpec

__all__ = [
    "CURATED_IMAGES",
    "RunLimits",
    "RunResult",
    "RunSpec",
    "build_docker_command",
    "inspect_image_digest",
    "inspect_runtime_metadata",
    "is_docker_available",
    "run_in_sandbox",
    "validate_image",
]
