"""The handlers that react to events (Contract.md section 11).

Both events modes run the same ones: with ``EVENTS_MODE=rabbitmq`` each consumer
reads the queue of its name (``consumers.py``); with ``inline`` the API runs them
from the outbox (``inline.py``). A handler works inside the given transaction,
together with the event's receipt, and must not commit.
"""

from __future__ import annotations

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

from Backend.events.event import BadEventError, Event, Handler
from Backend.studies.proposals import top_up_trials


def record_event(conn: Connection[DictRow], event: Event) -> None:
    """``results``: add the event to the audit log."""
    conn.execute(
        """
        insert into events (event_id, team_id, type, study_id, trial_id, attempt,
                            worker_id, request_id, payload, occurred_at)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        on conflict (event_id) do nothing
        """,
        (
            event.event_id,
            event.team_id,
            event.type,
            event.study_id,
            event.trial_id,
            event.attempt,
            event.payload.get("worker_id"),
            event.request_id,
            Jsonb(event.payload),
            event.occurred_at,
        ),
    )


def propose_trials(conn: Connection[DictRow], event: Event) -> None:
    """``strategy``: a trial finished, so propose the next ones or finish the study."""
    if event.study_id is None:
        raise BadEventError("trial.finished without a study_id")
    top_up_trials(conn, event.study_id, request_id=event.request_id)


# Event type -> consumer name -> handler. The ledger consumer arrives with A16.
HANDLERS: dict[str, dict[str, Handler]] = {
    "trial.finished": {"results": record_event, "strategy": propose_trials},
}
