"""Metadata shared by the real API and the mock, so both publish the same OpenAPI spec."""

from __future__ import annotations

from fastapi.security import HTTPBearer

API_TITLE = "JanusForge API"
API_VERSION = "1.0.0"
API_DESCRIPTION = "JanusForge control plane API. Contract: docs/Contract.md."

bearer_scheme = HTTPBearer(
    auto_error=False, description="Enrolment token for register, worker token otherwise"
)
