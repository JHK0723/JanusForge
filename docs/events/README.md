# Events

The envelope, routing keys and delivery modes are defined in Contract.md section 11. This page describes how each mode works (A10, A11).

Both modes run the same handlers (`Backend/events/handlers.py`), once per consumer and event:

| Consumer | On `trial.finished` |
| --- | --- |
| `results` | Adds the event to the `events` audit log |
| `strategy` | Proposes the study's next trials, or finishes the study |
| `ledger` | Arrives with A16 |

## `EVENTS_MODE=inline`

The API runs an event's handlers right after the result commits. Every 15 s it also reaps expired leases and tries every pending event again, which covers failed handlers and an API process that died before handling one. A handled event gets `published_at`. After 4 failed attempts the row stays in `outbox` with `last_error` set: that is this mode's dead letter. To try it again, set its `publish_attempts` to 0.

## `EVENTS_MODE=rabbitmq`

```
state change + outbox row  -->  relay  -->  janus.events  -->  queue  -->  consumer + receipt
      (one transaction)       (confirms)      (topic)                      (one transaction)
```

### Relay

```
EVENTS_MODE=rabbitmq DATABASE_URL=... AMQP_URL=... uv run python -m Backend.events.relay
```

- It polls `outbox` every second for rows with `published_at` null, and sets `published_at` only after the broker confirms the message.
- If it stops between the confirm and the commit, the event is published again. Delivery is at least once.
- Several relays can run at once: rows are locked with `SKIP LOCKED`. Order is not guaranteed, so handlers must work from database state.
- If the broker or the database is down, events wait in `outbox` and the relay reconnects, waiting 1 s at first and at most 30 s.
- A `trial.finished` event that no queue accepts (definitions not loaded) stays pending with `last_error` set, behind the other events.
- `trial.queued` and `study.stopped` have no queue until A13. The broker accepts and drops them, and they count as published.

### Consumers service

```
EVENTS_MODE=rabbitmq DATABASE_URL=... AMQP_URL=... uv run python -m Backend.events.consumers
```

It runs the `results` and `strategy` consumers and, every 15 s, the lease reaper (in this mode the API does not reap). Several instances can run at once. Run it together with the relay: without it, leases are not reaped and studies get no new trials.

A message whose handler fails is copied to a retry queue and comes back after 5 s, then 30 s, then 2 minutes. If the fourth attempt fails it goes to `<queue>.dead`. A message that is not a valid event goes there at once. The headers `x-janus-attempt` and `x-janus-error` (the error's type; the log has the details) say what happened. To try a dead message again after a fix, move it back to its queue with the management UI or a shovel, without its headers.

### Queues

`infra/rabbitmq/definitions.json` is the only place the topology is written; the code never declares it. It holds no accounts or passwords. Load it with the broker's `load_definitions` setting or `POST /api/definitions`.

| Queue | Routing key | Handler | Rejected messages go to |
| --- | --- | --- | --- |
| `results` | `trial.finished` | `record_event` | `results.dead` |
| `strategy` | `trial.finished` | `propose_trials` | `strategy.dead` |
| `ledger` | `trial.finished` | A16 | `ledger.dead` |

They are quorum queues (RabbitMQ 4). A message returned more than 20 times is dead-lettered. The arguments of an existing queue cannot be changed: delete the queue first, or use a new name. Messages wait in `ledger` until A16 adds its handler.

`retry.5s`, `retry.30s` and `retry.2m` are shared by all consumers: each returns a message to the queue its routing key names.

## Writing a consumer

Add the handler to `HANDLERS` in `Backend/events/handlers.py` under its queue's name, and the queue to `definitions.json`. Both modes then call `handler(conn, event)` inside a transaction that also stores a row in `event_receipts` (consumer, event_id).

- A second delivery finds the receipt and is skipped. If the handler fails, its work and the receipt are both rolled back.
- Use only the given `conn` and do not commit. Anything outside the database (an HTTP call, for example) is not covered by the receipt.
- If the database is down, the event is tried again once it is back, and this does not count as an attempt.
