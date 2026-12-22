"""Who is calling the researcher API (Contract.md section 7).

The caller sends a Supabase access token (``Authorization: Bearer <jwt>``). It is
verified locally with ``SUPABASE_JWT_SECRET`` (HS256, audience ``authenticated``,
``exp`` and ``sub`` required), with no network call per request. The caller's
team and role come from ``members``.

Until task A15: one team per user (a user in several teams gets 403), and no
row-level security yet, so every query filters on the caller's team_id itself.
A15 adds JWKS (asymmetric keys), role checks and row-level security.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from Backend.api.errors import ApiError

JWT_AUDIENCE = "authenticated"
MIN_SECRET_BYTES = 32  # Supabase JWT secrets are at least 32 characters

researcher_bearer = HTTPBearer(
    auto_error=False,
    scheme_name="SupabaseJWT",
    description="Supabase access token of a signed-in team member",
)
ResearcherCredentials = Annotated[HTTPAuthorizationCredentials | None, Depends(researcher_bearer)]


@dataclass(frozen=True)
class Caller:
    user_id: UUID
    team_id: UUID
    role: str


def _user_id(token: str, secret: str) -> UUID:
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            audience=JWT_AUDIENCE,
            options={"require": ["exp", "sub"]},
        )
        return UUID(str(claims["sub"]))
    except (jwt.InvalidTokenError, ValueError) as exc:
        raise ApiError(401, "unauthorized", "invalid or expired access token") from exc


def require_caller(request: Request, credentials: ResearcherCredentials) -> Caller:
    if credentials is None or not credentials.credentials:
        raise ApiError(401, "unauthorized", "missing bearer token")
    secret: str | None = request.app.state.jwt_secret
    if not secret or len(secret.encode()) < MIN_SECRET_BYTES:
        raise ApiError(500, "internal", "researcher sign-in is not configured on this server")
    user_id = _user_id(credentials.credentials, secret)
    with request.app.state.worker_api.pool.connection() as conn:
        rows = conn.execute(
            "select team_id, role from members where user_id = %s limit 2", (user_id,)
        ).fetchall()
    if not rows:
        raise ApiError(403, "forbidden", "you are not a member of any team")
    if len(rows) > 1:
        raise ApiError(403, "forbidden", "members of several teams are not supported yet")
    return Caller(user_id=user_id, team_id=rows[0]["team_id"], role=rows[0]["role"])


CallerDep = Annotated[Caller, Depends(require_caller)]
