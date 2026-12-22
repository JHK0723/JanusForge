# Events

The envelope, routing keys and delivery modes are defined in Contract.md section 11. This page describes how `EVENTS_MODE=rabbitmq` works (A10).

```
state change + outbox row  -->  relay  -->  janus.events  -->  queue  -->  consumer + receipt
      (one transaction)       (confirms)      (topic)                      (one transaction)
```

## Relay

```
EVENTS_MODE=rabbitmq DATABASE_URL=... AMQP_URL=... uv run python -m Backend.events.relay
```

- It polls `outbox` every second for rows with `published_at` null, and sets `published_at` only after the broker confirms the message.
- If it stops between the confirm and the commit, the event is published again. Delivery is at least once.
- Several relays can run at once: rows are locked with `SKIP LOCKED`. Order is not guaranteed, so handlers must work from database state.
- If the broker or the database is down, events wait in `outbox` and the relay reconnects, waiting 1 s at first and at most 30 s.
- A `trial.finished` event that no queue accepts (definitions not loaded) stays pending with `last_error` set, behind the other events.
- `trial.queued` and `study.stopped` have no queue until A13. The broker accepts and drops them, and they count as published.

## Queues

`infra/rabbitmq/definitions.json` is the only place the topology is written; the code never declares it. It holds no accounts or passwords. Load it with the broker's `load_definitions` setting or `POST /api/definitions`.

| Queue | Routing key | Handler | Rejected messages go to |
| --- | --- | --- | --- |
| `results` | `trial.finished` | A11 | `results.dead` |
| `strategy` | `trial.finished` | A11 | `strategy.dead` |
| `ledger` | `trial.finished` | A16 | `ledger.dead` |

They are quorum queues (RabbitMQ 4). A message returned more than 20 times is dead-lettered. The arguments of an existing queue cannot be changed: delete the queue first, or use a new name. Until A11 and A16 add the handlers, messages pile up in these queues, so keep `EVENTS_MODE=inline`.

## Writing a consumer

`run_consumer(pool, amqp_url, queue, handler, stop)` in `Backend/events/consumer.py` calls `handler(conn, event)` inside a transaction that also stores a row in `event_receipts` (consumer, event_id).

- A second delivery finds the receipt and is skipped. If the handler fails, its work and the receipt are both rolled back.
- Use only the given `conn` and do not commit. Anything outside the database (an HTTP call, for example) is not covered by the receipt.
- Handled: acknowledged after the commit. Handler error or unreadable message: `<queue>.dead`. Database down: redelivered once it is back.
- A11 adds capped retries before the dead-letter queue.
