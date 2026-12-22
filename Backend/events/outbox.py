"""Write an event to the outbox in the caller's transaction (CLAUDE.md hard rule 7).

The envelope is the one in Contract.md section 11. The relay (A10) publishes
rows with ``published_at`` null; consumers dedupe on ``event_id``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

RoutingKey = Literal["trial.queued", "trial.finished", "study.stopped"]


def write_outbox(
    conn: Connection[Any],
    *,
    routing_key: RoutingKey,
    team_id: UUID,
    study_id: UUID | None,
    trial_id: UUID | None = None,
    attempt: int | None = None,
    payload: dict[str, Any] | None = None,
    request_id: str = "",
) -> UUID:
    event_id = uuid.uuid4()
    envelope = {
        "event_id": str(event_id),
        "type": routing_key,
        "occurred_at": datetime.now(UTC).isoformat(),
        "request_id": request_id,
        "team_id": str(team_id),
        "study_id": str(study_id) if study_id else None,
        "trial_id": str(trial_id) if trial_id else None,
        "attempt": attempt,
        "payload": payload or {},
    }
    conn.execute(
        "insert into outbox (event_id, team_id, routing_key, envelope) values (%s, %s, %s, %s)",
        (event_id, team_id, routing_key, Jsonb(envelope)),
    )
    return event_id
