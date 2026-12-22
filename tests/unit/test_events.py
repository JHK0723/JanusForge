"""A10: event parsing and the queue definitions, without a broker or database."""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pika
import pytest
from pika.adapters.blocking_connection import BlockingChannel

from Backend.events.broker import DEAD_EXCHANGE, EXCHANGE, run_service, run_with_reconnect
from Backend.events.consumer import ATTEMPT_HEADER, ERROR_HEADER, RETRY_STEPS, forward_failed
from Backend.events.event import BadEventError, parse_event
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
    consumers = {n for n in queues if not n.endswith(".dead") and not n.startswith("retry.")}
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


def test_each_retry_step_waits_and_returns_to_the_queue_it_came_from() -> None:
    d = json.loads(DEFINITIONS.read_text(encoding="utf-8"))
    queues = {q["name"]: q["arguments"] for q in d["queues"]}
    kinds = {e["name"]: e["type"] for e in d["exchanges"]}
    for step in RETRY_STEPS:
        [queue] = [b["destination"] for b in d["bindings"] if b["source"] == step.exchange]
        assert kinds[step.exchange] == "fanout"  # any routing key, and it is kept
        assert queues[queue]["x-message-ttl"] == step.delay_s * 1000
        assert queues[queue]["x-dead-letter-exchange"] == ""  # routes by queue name
        assert "x-dead-letter-routing-key" not in queues[queue]


class RecordingChannel:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def basic_publish(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


def forward(error: Exception, headers: dict[str, Any] | None) -> tuple[bool, dict[str, Any]]:
    channel = RecordingChannel()
    properties = pika.BasicProperties(message_id="m1", type="trial.finished", headers=headers)
    dead = forward_failed(cast(BlockingChannel, channel), "results", properties, b"body", error)
    [call] = channel.calls
    assert (call["routing_key"], call["body"], call["mandatory"]) == ("results", b"body", True)
    assert call["properties"].message_id == "m1"
    return dead, call


def test_failures_back_off_and_then_go_to_the_dead_letter_queue() -> None:
    headers: dict[str, Any] | None = None
    seen = []
    for _ in range(4):
        dead, call = forward(RuntimeError("secret detail"), headers)
        headers = call["properties"].headers
        assert headers is not None
        assert headers[ERROR_HEADER] == "RuntimeError"  # the type only
        seen.append((dead, call["exchange"], call["properties"].expiration))
    assert seen == [
        (False, "janus.retry.5s", "5000"),
        (False, "janus.retry.30s", "30000"),
        (False, "janus.retry.2m", "120000"),
        (True, DEAD_EXCHANGE, None),
    ]
    assert headers is not None and headers[ATTEMPT_HEADER] == 4


def test_an_unreadable_message_is_not_retried() -> None:
    dead, call = forward(BadEventError("not JSON"), None)
    assert dead and call["exchange"] == DEAD_EXCHANGE


@pytest.mark.parametrize("mode", [None, "inline"])
def test_services_refuse_to_run_in_inline_mode(
    monkeypatch: pytest.MonkeyPatch, mode: str | None
) -> None:
    monkeypatch.setenv("DATABASE_URL", "x")
    monkeypatch.setenv("AMQP_URL", "x")
    monkeypatch.delenv("EVENTS_MODE", raising=False)
    if mode:
        monkeypatch.setenv("EVENTS_MODE", mode)
    with pytest.raises(SystemExit, match="EVENTS_MODE=rabbitmq"):
        run_service(lambda *_: pytest.fail("started"))
