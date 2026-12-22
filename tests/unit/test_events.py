"""A10: event parsing and the queue definitions, without a broker or database."""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from Backend.events.broker import EXCHANGE, run_with_reconnect
from Backend.events.consumer import BadEventError, parse_event
from Backend.events.relay import ROUTED_KEYS

DEFINITIONS = Path(__file__).resolve().parents[2] / "infra" / "rabbitmq" / "definitions.json"


def envelope(**changes: Any) -> dict[str, Any]:
    return {
        "event_id": str(uuid.uuid4()),
        "type": "trial.finished",
        "occurred_at": "2026-12-22T10:00:00+00:00",
        "request_id": "req-1",
        "team_id": str(uuid.uuid4()),
        "study_id": str(uuid.uuid4()),
        "trial_id": None,
        "attempt": 1,
        "payload": {"status": "SUCCEEDED"},
    } | changes


def test_parse_event_reads_the_contract_envelope() -> None:
    raw = envelope()
    event = parse_event(json.dumps(raw).encode())
    assert str(event.event_id) == raw["event_id"]
    assert (event.type, event.attempt, event.trial_id) == ("trial.finished", 1, None)
    assert event.payload == {"status": "SUCCEEDED"}


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"\xff\xfe",
        b"[]",
        b"{}",
        json.dumps(envelope(event_id="nope")).encode(),
        json.dumps(envelope(team_id=None)).encode(),
        json.dumps(envelope(attempt="1")).encode(),
        json.dumps(envelope(payload=[])).encode(),
    ],
)
def test_parse_event_rejects_anything_else(body: bytes) -> None:
    with pytest.raises(BadEventError):
        parse_event(body)


def test_definitions_give_every_consumer_queue_a_dead_letter_queue() -> None:
    d = json.loads(DEFINITIONS.read_text(encoding="utf-8"))
    assert "users" not in d  # accounts and passwords never live in this file
    queues = {q["name"]: q for q in d["queues"]}
    bound = {(b["source"], b["routing_key"], b["destination"]) for b in d["bindings"]}
    consumers = {name for name in queues if not name.endswith(".dead")}
    assert consumers == {"results", "ledger", "strategy"}  # Contract.md section 11
    for name in consumers:
        args = queues[name]["arguments"]
        dead = (args["x-dead-letter-exchange"], args["x-dead-letter-routing-key"], f"{name}.dead")
        assert dead in bound
        assert f"{name}.dead" in queues
        assert (EXCHANGE, "trial.finished", name) in bound
    assert {key for source, key, _ in bound if source == EXCHANGE} == ROUTED_KEYS


def test_reconnect_backs_off_and_resets_once_a_session_works() -> None:
    waits: list[float] = []

    class Stop(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            assert timeout is not None
            waits.append(timeout)
            return False

    stop = Stop()
    runs = 0

    def session(working: Callable[[], None]) -> None:
        nonlocal runs
        runs += 1
        if runs == 5:
            working()
        if runs == 7:
            stop.set()
            return
        raise ConnectionError

    run_with_reconnect("test", session, stop, retry_min_s=1, retry_max_s=4)
    assert waits == [1, 2, 4, 4, 1, 2]
