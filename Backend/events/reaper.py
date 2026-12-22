"""Run the lease reaper (A9) on a timer.

``reap_expired_leases()`` (supabase/migrations/20261222120000_reap_expired_leases.sql)
does the work in one transaction: requeue or fail each expired lease and write
its outbox event. This module calls it.

With ``EVENTS_MODE=inline`` the API runs the timer; with ``rabbitmq`` the
consumers service does. Several reapers are safe: the SQL function locks rows
with SKIP LOCKED, so two runs never reap the same trial. In inline mode the same
timer then dispatches every pending event, including those the reaper wrote.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg_pool import ConnectionPool
from starlette.concurrency import run_in_threadpool

from Backend.events.inline import dispatch_pending

log = logging.getLogger(__name__)

REAP_BATCH = 500
REAP_INTERVAL_SECONDS = 15.0


@dataclass(frozen=True)
class ReapedTrial:
    trial_id: UUID
    team_id: UUID
    study_id: UUID
    attempt: int
    outcome: str  # "requeued" or "failed"


def reap_once(
    pool: ConnectionPool[Connection[DictRow]], *, limit: int = REAP_BATCH
) -> list[ReapedTrial]:
    """One pass: reap up to ``limit`` expired leases and commit."""
    with pool.connection() as conn:
        rows = conn.execute("select * from reap_expired_leases(%s)", (limit,)).fetchall()
    reaped = [ReapedTrial(**row) for row in rows]
    if reaped:
        log.info(
            "reaped expired leases",
            extra={
                "requeued": sum(1 for r in reaped if r.outcome == "requeued"),
                "failed": sum(1 for r in reaped if r.outcome == "failed"),
            },
        )
    return reaped


def reap_and_handle(pool: ConnectionPool[Connection[DictRow]], *, inline_events: bool) -> int:
    """Reap until no expired lease is left; returns how many trials were reaped."""
    total = 0
    while True:
        reaped = reap_once(pool)
        total += len(reaped)
        if len(reaped) < REAP_BATCH:
            break
    if inline_events:
        dispatch_pending(pool)
    return total


async def run_reaper(
    pool: ConnectionPool[Connection[DictRow]], *, interval_s: float, inline_events: bool
) -> None:
    """Reap every ``interval_s`` seconds until cancelled. Errors are logged, not raised."""
    while True:
        try:
            await run_in_threadpool(reap_and_handle, pool, inline_events=inline_events)
        except Exception:
            log.exception("lease reaper pass failed")
        await asyncio.sleep(interval_s)
