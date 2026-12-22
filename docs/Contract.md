# JanusForge: Contract

Status: draft v0.1. This file is the single agreement between Person A and Person B. If it disagrees with `PLAN.md` or `TEAM_TASKS.md`, this file wins. If it disagrees with the code, the code is wrong or this file needs a change (see section 14).

## 1. Who is who

| | Person A | Person B |
| --- | --- | --- |
| Role | Platform Lead | Runtime and Product Lead |
| Owns | Control plane, database, messaging, gateway, observability, infrastructure, CI/CD | Worker, sandbox, search strategies, web app, worker packaging |
| One-line summary | Everything that runs on the server and everything that checks it | Everything that runs on a worker machine or in the browser |

## 2. Rules that prevent contradictions

1. **One owner per thing.** Every path, table, endpoint, event, setting and metric below has exactly one owner. Only the owner changes it. Anyone else proposes a change through section 14.
2. **The contract is code too.** The HTTP contract is `docs/api/openapi.json`, generated from the FastAPI app and committed. Event schemas live in `docs/events/*.json`. Both are owned by Person A and reviewed by Person B.
3. **Additive within `v1`.** Adding an optional field or a new endpoint is allowed. Removing, renaming or changing the meaning of anything needs a contract change with both approvals.
4. **Consumers never reach around the contract.** The web app calls only the HTTP API. The worker calls only the worker endpoints. Neither touches the database or the broker.
5. **Precedence:** `Contract.md`, then `PLAN.md`, then `TEAM_TASKS.md`, then code comments.
6. **If it is not written here, ask before building it.** Open an issue labelled `contract-question`.

## 3. Ownership map

| Path | Owner |
| --- | --- |
| `Backend/` except the three below | A |
| `Backend/events/`, `Backend/telemetry/` | A |
| `Backend/search/` | B |
| `supabase/migrations/` | A |
| `infra/`, `.github/`, `docker-compose*.yml`, `Dockerfile*` | A |
| `simulator/`, `tests/load/` | A |
| `docs/api/`, `docs/events/` | A (B reviews) |
| `Engine/` | B |
| `sandbox/` | B |
| `web/` | B |
| `tests/` except `tests/load/` | Written by the owner of the code under test; `test-engineer` agent for gaps |
| `docs/Contract.md`, `docs/PLAN.md` | Joint: both approve every change |
| `docs/TEAM_TASKS.md` | Each person edits only their own section |
| `CLAUDE.md`, `.claude/`, `CODEOWNERS` | Joint |
| `docs/RUNBOOK.md` | A |
| `README.md`, worker install docs | B for worker and web sections, A for server sections |

## 4. Who owns which tables

Only Person A writes migrations. Person B never reads or writes tables directly; B's code gets data through Python interfaces (section 9) or the HTTP API.

| Table | Purpose |
| --- | --- |
| `teams`, `members` | Team membership and roles (`admin`, `member`) |
| `studies` | One researcher request, including caps |
| `trials` | One runnable unit with lease and attempt |
| `reproductions` | Re-runs of a trial from its bundle |
| `workers` | Registered machines and declared hardware |
| `outbox` | Events written with each state change |
| `events` | Append-only audit log |
| `event_receipts` | Which consumer has handled which event (dedupe) |
| `usage_ledger` | Usage entries against caps, unique on (trial_id, attempt, reason) |

Every row except `teams` carries a `team_id`; row-level security restricts rows to the caller's team. There are no credits or balances anywhere.

## 5. Status values

- Trial: `QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLED`. A claim sets `RUNNING` and a lease.
- Study: `ACTIVE`, `STOPPED_AT_CAP`, `COMPLETED`, `CANCELLED`, `FAILED`.
- Reproduction: `QUEUED`, `RUNNING`, `MATCHED`, `MISMATCHED`, `FAILED`.

Leases are expired by a reaper function (`reap_expired_leases()`), run on a timer by the consumers service or by the periodic trigger in inline mode; `pg_cron` is optional. Only the API changes a status. Workers report outcomes; they never set a status.

## 6. Worker API (owner A, consumer B)

Base path `/v1`, through the gateway. Auth: `Authorization: Bearer <worker_token>` (issued at registration). Every request may carry `X-Request-ID`; the gateway adds one if missing and echoes it back.

| Method and path | Request | Response |
| --- | --- | --- |
| `POST /v1/workers/register` | `{name, hardware, slots, labels}` using a team enrolment token | `{worker_id, worker_token}` |
| `POST /v1/workers/heartbeat` | `{worker_id, slots_free, hardware?}` | `204` |
| `POST /v1/trials/claim?wait=<seconds>` | `{slots_free}` | `200` trial assignment, or `204` if nothing fits before `wait` expires |
| `POST /v1/trials/{trial_id}/heartbeat` | `{attempt}` | `200 {lease_expires_at}` |
| `POST /v1/trials/{trial_id}/upload-url` | `{attempt, name, size_bytes}` | `{url, path, expires_at}` |
| `POST /v1/trials/{trial_id}/result` | `{attempt, status, metric?, error?, bundle, gpu_seconds, artifacts}` | `204` |

`hardware` is `{cpu_cores, ram_gb, gpus: [{index, name, vram_gb}]}`.

Trial assignment (response of claim):

```json
{
  "trial_id": "uuid",
  "attempt": 1,
  "lease_expires_at": "2026-01-01T00:00:00Z",
  "study_id": "uuid",
  "params": {},
  "seed": 0,
  "code_ref": {"kind": "storage", "path": "..."},
  "dataset_ref": {"kind": "url", "url": "..."},
  "requirements": {"min_vram_gb": 0, "min_ram_gb": 0, "requires_gpu": false},
  "image": "curated-image-name",
  "limits": {"cpus": 2, "memory_gb": 8, "timeout_s": 3600}
}
```

**Fencing.** `attempt` is sent on every call about a trial. If it is older than the current attempt, the API replies `409` with code `stale_attempt` and the worker must stop work on that trial and discard its output. If the lease expired and the trial was requeued, the reply is `409 lease_lost`.

**Failure reporting.** A worker never reports `SUCCEEDED` unless the result and its required artifacts were uploaded. If an upload fails, it reports `FAILED` with `error`.

## 7. Researcher API (owner A, consumer B's web app)

Auth: Supabase JWT in `Authorization: Bearer`. Lists use cursor pagination: `?limit=` (default 50, max 200) and `?cursor=`; responses are `{items, next_cursor}`.

| Method and path | Purpose |
| --- | --- |
| `POST /v1/studies` | Create a study (section 8) |
| `GET /v1/studies`, `GET /v1/studies/{id}` | List and read |
| `POST /v1/studies/{id}/cancel` | Cancel a study and its queued trials |
| `GET /v1/studies/{id}/trials` | Trials of a study |
| `GET /v1/trials/{id}` | One trial with its bundle and artifact links |
| `POST /v1/trials/{id}/reproduce` | Queue a re-run from the bundle |
| `GET /v1/workers` | Fleet view |
| `GET /v1/stream?study_id=` | Server-sent events for live updates |
| `GET /v1/me` | Caller, team and role |

**Errors** always use `{"error": {"code": "<snake_case>", "message": "...", "request_id": "..."}}`. Codes used: `unauthorized`, `forbidden`, `not_found`, `validation_error`, `stale_attempt`, `lease_lost`, `cap_reached`, `rate_limited`, `internal`.

**Client.** B's web app uses a client generated from `docs/api/openapi.json`. B never hand-writes request types.

## 8. Study definition

Created through `POST /v1/studies`. A owns the envelope; B owns the meaning of `search_space` and `strategy.config`.

```json
{
  "name": "string",
  "code_ref": {"kind": "upload", "upload_id": "..."},
  "dataset_ref": {"kind": "url", "url": "..."},
  "direction": "maximize",
  "search_space": {"lr": {"type": "float", "low": 0.0001, "high": 0.05, "log": true}},
  "strategy": {"type": "random", "config": {}},
  "caps": {"max_trials": 50, "max_gpu_hours": 10, "max_llm_tokens": 0},
  "requirements": {"min_vram_gb": 0, "min_ram_gb": 0, "requires_gpu": false},
  "reproduce_tolerance": {"mode": "relative", "value": 0.02},
  "image": "janusforge/python-cpu:3.12",
  "limits": {"cpus": 2, "memory_gb": 4, "timeout_s": 3600},
  "seed": 42
}
```

`image`, `limits` and `seed` are optional. `image` must be a curated sandbox image (default: the CPU or GPU image, per `requirements`). `limits` apply to each trial's container (default 2 cpus, 4 GB, 3600 s). Without `seed` the server picks one and stores it.

`strategy.type` is one of `random`, `tpe`, `llm`. Caps are enforced on the server before any trial is proposed. Training code reads its parameters from the `JANUS_TRIAL_PARAMS` environment variable (JSON) and prints `METRIC=<float>`; the last such line wins.

## 9. Python interfaces between A and B

**SearchStrategy** (owner B, in `Backend/search/`; called by A's consumers). Strategies hold no state of their own: A passes history in and stores nothing the strategy owns.

```python
class TrialSpec(TypedDict):
    params: dict[str, Any]
    seed: int

class SearchStrategy(Protocol):
    def propose(self, study: StudyView, history: Sequence[TrialView], n: int) -> list[TrialSpec]: ...
```

`StudyView` and `TrialView` are read-only dataclasses defined in `Backend/search/types.py` (owner B) and filled by A from the database. `propose` must be deterministic for the same inputs and the study's seed, must return only values inside `search_space`, and must never do I/O except the `llm` strategy's model call. An invalid or over-budget LLM proposal is rejected and logged, and after repeated failures the strategy falls back to `tpe`.

**Sandbox runner** (owner B, in `sandbox/`; called by B's worker only).

```python
class RunSpec(TypedDict):
    image: str
    workdir: str
    command: list[str]
    env: dict[str, str]          # allow-list only; never the worker's environment
    limits: dict                 # cpus, memory_gb, pids, timeout_s
    gpu_index: int | None

class RunResult(TypedDict):
    exit_code: int
    timed_out: bool
    metric: float | None
    stdout_path: str
    artifacts: list[str]
    duration_s: float
```

## 10. Reproducibility bundle (produced by B's worker, stored by A)

```json
{
  "code_sha256": "...",
  "image_digest": "...",
  "dataset_sha256": "...",
  "seed": 0,
  "params": {},
  "python_version": "...",
  "libraries": {"name": "version"},
  "hardware": {"cpu_cores": 0, "ram_gb": 0, "gpu": "..."},
  "started_at": "...",
  "finished_at": "..."
}
```

A stores the bundle with the trial and exposes it read-only. A reproduction creates a new trial copy with the same bundle fields; the match test is done by A using the study's `reproduce_tolerance`.

## 11. Events (owner A)

One topic exchange `janus.events`. Queues and bindings are defined in `infra/rabbitmq/definitions.json`. Delivery is at least once; consumers dedupe on `event_id`.

| Routing key | Published when | Consumed by |
| --- | --- | --- |
| `trial.queued` | Trials are inserted or requeued | Dispatcher (wakes long-polling workers) |
| `trial.finished` | A result is stored (any status) | `results`, `ledger`, `strategy` queues |
| `study.stopped` | A study reaches a cap, completes or is cancelled | Stream and notifications |

Envelope:

```json
{"event_id": "uuid", "type": "trial.finished", "occurred_at": "...", "request_id": "...",
 "team_id": "uuid", "study_id": "uuid", "trial_id": "uuid", "attempt": 1, "payload": {}}
```

**Delivery modes.** `EVENTS_MODE=rabbitmq` (full stack) publishes to RabbitMQ. `EVENTS_MODE=inline` (hosted demo) runs the same handlers inside the API process after the commit and from a periodic trigger, with no broker. The envelope, routing keys and idempotency rules are identical in both modes.

B's code never publishes or consumes events.

## 12. Configuration names

Each setting has one owner. Anything else must be added here first.

| Variable | Used by | Owner |
| --- | --- | --- |
| `DATABASE_URL`, `AMQP_URL`, `SUPABASE_URL`, `SUPABASE_JWT_SECRET` or `SUPABASE_JWKS_URL`, `SUPABASE_SERVICE_KEY` | API, consumers (never workers, never web) | A |
| `LLM_PROVIDER` (`ollama` or `gemini`), `LLM_BASE_URL`, `LLM_API_KEY` (only for `gemini`) | Server-side LLM strategy | B names them, A injects them in deploy |
| `EVENTS_MODE` (`rabbitmq` or `inline`) | API, consumers | A |
| `MAX_ARTIFACT_MB` (default 50) | API | A |
| `LOG_LEVEL`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `SERVICE_NAME` | All Python components | A |
| `JANUS_API_URL`, `JANUS_ENROLMENT_TOKEN`, `JANUS_WORKER_TOKEN`, `JANUS_WORKSPACE_DIR`, `JANUS_MAX_SLOTS` | Worker | B |
| `VITE_API_URL`, `VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY` | Web app | B |

Secrets never appear in code, tests, images, logs or the web bundle.

## 13. Logging and metrics

**Logs** are JSON, one object per line, produced by the shared module in `Backend/telemetry/` (owner A). The worker imports the same module. Required fields: `timestamp` (UTC ISO 8601), `level`, `service`, `message`, `request_id`; and where known `team_id`, `study_id`, `trial_id`, `attempt`, `worker_id`. Never log secrets, tokens, dataset URLs with credentials or full submitted code.

**Metrics** are named with the `janus_` prefix (owner A): `janus_claim_duration_seconds` (histogram), `janus_trials_total{status}`, `janus_queue_depth`, `janus_queue_oldest_age_seconds`, `janus_workers_online`, `janus_lease_expiries_total`, `janus_outbox_pending`, `janus_study_usage_ratio`. Labels are low-cardinality only: never `trial_id`, `worker_id`, `study_id` or `team_id`.

## 14. How to change this contract

1. Open an issue labelled `contract-change` stating what changes, why, and who is affected.
2. The owner of the thing makes the change in a pull request that updates this file, `docs/api/openapi.json` or `docs/events/` where relevant, and the contract tests.
3. The other person approves. Until it merges, nobody builds against the proposal.
4. Anything breaking inside `v1` also needs a short migration note in the pull request.

If one person is blocked by the other's part, the blocked person builds against the mock described in `TEAM_TASKS.md` and does not edit the other person's paths.

## 15. Questions to settle before Phase 1 ends

- Exact JSON for `search_space` types beyond float, int and categorical.
- Whether a worker token is per machine or per team.
- Allowed artifact extensions (start from the current whitelist: png, jpg, jpeg, svg, gif, webp, log, txt). The size cap is fixed at 50 MB to match the free Supabase upload limit.
- Retry limit per trial and lease length defaults.
