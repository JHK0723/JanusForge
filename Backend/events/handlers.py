"""Handlers that react to events (Contract.md section 11).

With ``EVENTS_MODE=inline`` (the default until the RabbitMQ consumers of A10
and A11 exist) the API calls these itself after the committing transaction.
With ``EVENTS_MODE=rabbitmq`` the strategy consumer will call the same function.
Handlers work from database state, so running one twice changes nothing.
"""

from __future__ import annotations

import logging
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg_pool import ConnectionPool

from Backend.studies.proposals import top_up_trials

log = logging.getLogger(__name__)


def on_trial_finished(
    pool: ConnectionPool[Connection[DictRow]], study_id: UUID, request_id: str = ""
) -> None:
    """A trial of the study finished: propose its next trials, or finish the study."""
    try:
        with pool.connection() as conn:
            top_up_trials(conn, study_id, request_id=request_id)
    except Exception:
        # The next finished trial of the study runs this again; A10 adds retries.
        log.exception("proposing trials failed", extra={"study_id": str(study_id)})
