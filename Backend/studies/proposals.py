"""The strategy call site (A12): keep a study's queue topped up with proposed trials.

``top_up_trials`` runs inside the caller's transaction and locks the study row,
so two callers (study creation, a finished trial) never both propose for the
same study at once. It works from what is in the database, not from the event
that triggered it, so running it twice in a row inserts nothing the second time:
redelivered events are harmless.

Caps are enforced here, before anything is proposed (Contract.md section 8):
``max_trials`` counts every trial; ``max_gpu_hours`` sums the GPU seconds the
workers reported. Once a cap is reached nothing more is proposed, and when no
trial is left running the study stops (COMPLETED for max_trials,
STOPPED_AT_CAP for max_gpu_hours). A16 moves the usage sum to usage_ledger and
adds max_llm_tokens.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

from Backend.events.outbox import write_outbox
from Backend.search import StudyView, TrialView, create_strategy

log = logging.getLogger(__name__)

# How many trials of one study may be QUEUED or RUNNING at once. A small window
# lets a sequential strategy (tpe, llm) learn from results between proposals.
QUEUE_DEPTH = 8


class ProposalError(Exception):
    """The strategy returned something that cannot become a trial."""


@dataclass(frozen=True)
class TopUpResult:
    queued: list[UUID]
    completed: bool = False


def _check_specs(specs: Any, n: int, space_keys: set[str]) -> list[tuple[dict[str, Any], int]]:
    if not isinstance(specs, list) or len(specs) > n:
        raise ProposalError(f"strategy must return a list of at most {n} proposals")
    checked: list[tuple[dict[str, Any], int]] = []
    for spec in specs:
        params = spec.get("params") if isinstance(spec, dict) else None
        seed = spec.get("seed") if isinstance(spec, dict) else None
        if not isinstance(params, dict) or set(params) != space_keys:
            raise ProposalError("each proposal's params must name exactly the search_space keys")
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ProposalError("each proposal's seed must be an int")
        try:
            json.dumps(params, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ProposalError(f"params are not plain finite JSON: {exc}") from exc
        checked.append((params, seed))
    return checked


def _stop(conn: Connection[DictRow], study: DictRow, request_id: str, *, gpu_cap: bool) -> None:
    status, reason = ("STOPPED_AT_CAP", "max_gpu_hours") if gpu_cap else ("COMPLETED", None)
    conn.execute(
        "update studies set status = %s, stop_reason = %s, finished_at = now() where id = %s",
        (status, reason, study["id"]),
    )
    write_outbox(
        conn,
        routing_key="study.stopped",
        team_id=study["team_id"],
        study_id=study["id"],
        payload={"status": status, "reason": reason or "no_trials_left"},
        request_id=request_id,
    )


def top_up_trials(
    conn: Connection[DictRow], study_id: UUID, *, request_id: str = ""
) -> TopUpResult:
    study = conn.execute("select * from studies where id = %s for update", (study_id,)).fetchone()
    if study is None or study["status"] != "ACTIVE":
        return TopUpResult(queued=[])

    rows = conn.execute(
        "select id, params, seed, status, metric, gpu_seconds from trials "
        "where study_id = %s order by seq",
        (study_id,),
    ).fetchall()
    active = sum(1 for r in rows if r["status"] in ("QUEUED", "RUNNING"))
    gpu_cap = sum(r["gpu_seconds"] for r in rows) >= study["max_gpu_hours"] * 3600
    room = 0 if gpu_cap else min(QUEUE_DEPTH - active, study["max_trials"] - len(rows))

    specs: list[tuple[dict[str, Any], int]] = []
    if room > 0:
        view = StudyView(
            study_id=str(study["id"]),
            direction=study["direction"],
            search_space=study["search_space"],
            strategy_type=study["strategy_type"],
            strategy_config=study["strategy_config"],
            seed=study["seed"],
        )
        history = [
            TrialView(
                trial_id=str(r["id"]),
                params=r["params"],
                seed=r["seed"],
                status=r["status"],
                metric=r["metric"] if r["metric"] is None or math.isfinite(r["metric"]) else None,
            )
            for r in rows
        ]
        proposed = create_strategy(study["strategy_type"]).propose(view, history, room)
        specs = _check_specs(proposed, room, set(study["search_space"]))

    if not specs:
        # Nothing running and nothing more to propose: the study is finished.
        if active == 0:
            _stop(conn, study, request_id, gpu_cap=gpu_cap)
            return TopUpResult(queued=[], completed=True)
        return TopUpResult(queued=[])

    queued: list[UUID] = []
    for params, seed in specs:
        row = conn.execute(
            """
            insert into trials (team_id, study_id, params, seed,
                                min_vram_gb, min_ram_gb, requires_gpu)
            values (%s, %s, %s, %s, %s, %s, %s)
            returning id
            """,
            (
                study["team_id"],
                study_id,
                Jsonb(params),
                seed,
                study["min_vram_gb"],
                study["min_ram_gb"],
                study["requires_gpu"],
            ),
        ).fetchone()
        assert row is not None
        queued.append(row["id"])
        write_outbox(
            conn,
            routing_key="trial.queued",
            team_id=study["team_id"],
            study_id=study_id,
            trial_id=row["id"],
            attempt=0,
            request_id=request_id,
        )
    log.info("proposed trials", extra={"study_id": str(study_id), "count": len(queued)})
    return TopUpResult(queued=queued)
