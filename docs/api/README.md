# API contract

`openapi.json` is generated from the FastAPI app and committed. Never edit it by hand:

```
uv run python -m Backend.tools.export_openapi          # regenerate
uv run python -m Backend.tools.export_openapi --check  # CI: fail if stale
```

Request and response models live in `Backend/api/worker_schemas.py`. Changing them changes this file and needs both people to review (Contract.md section 2).

## Real worker API (A8)

`Backend/main.py` serves every endpoint in Contract.md section 6 against Postgres. It needs `DATABASE_URL` pointing at a database with every migration in `supabase/migrations/` applied:

```
DATABASE_URL=postgresql://... uv run uvicorn Backend.main:app --reload
```

| Call | Behaviour |
| --- | --- |
| Register | The bearer token is the team enrolment token, matched by its sha256 against `teams.enrolment_token_hash`. Returns a new worker token; only its sha256 is stored. |
| Any other call | The bearer token is a worker token. Unknown or revoked: `401 unauthorized`. |
| Worker heartbeat | Records `slots_free` and the heartbeat time, and the hardware if sent. Another `worker_id`: `403 forbidden`; `slots_free` above the registered slots: `422`. |
| Claim | Calls `claim_trial()` (A7) with a 60 s lease. With nothing that fits it polls every second until `wait` (max 60) runs out, then answers `204`. `slots_free: 0` answers `204` at once. |
| Trial of another team, or unknown | `404 not_found` |
| `attempt` is not the trial's current attempt, or another worker holds it | `409 stale_attempt` |
| Right attempt, but the trial is no longer `RUNNING` or its lease has expired | `409 lease_lost` |
| Trial heartbeat | Extends the lease to 60 s from now. |
| Upload URL | Path `trials/{trial_id}/{attempt}/{name}`. Until A17 the URL is a dev store on the API itself (HMAC-signed with a per-process key, 5 minutes, exact size). |
| Result | Stores the outcome, clears the lease and writes one `trial.finished` outbox row in the same transaction. Every artifact must be a path returned by upload URL for this attempt. Sending the same attempt's result again answers `204` and changes nothing (the first report wins). |

## Lease reaper (A9)

A worker that stops heartbeating loses its trial when the lease runs out (60 s by default). `reap_expired_leases(p_limit)` (migration `20261222120000`) takes up to `p_limit` expired `RUNNING` trials, oldest expiry first, with `FOR UPDATE SKIP LOCKED`:
- **Attempts left** (`attempt < max_attempts`, default 3): back to `QUEUED`, with no worker and no lease. The trial keeps its `queued_at`, so it keeps its place in the queue. It writes a `trial.queued` event with payload `{reason: "lease_expired", worker_id}`.
- **Last attempt:** `FAILED`, with an `error` and `finished_at`. It writes a `trial.finished` event (status `FAILED`, reason `lease_expired`).

The outbox row is written in the same transaction as the status change. The old worker's next call gets `409 lease_lost`, or `409 stale_attempt` once another worker has claimed the trial (the claim raises `attempt`).

**Who runs it.**
- The API runs it at startup and then every 15 s, in both events modes (`create_app(reaper_interval_seconds=...)`; `None` turns it off).
- Several API instances are safe: rows are locked with `SKIP LOCKED`, so no trial is reaped twice.
- With `EVENTS_MODE=inline`, the API also runs the strategy handler for each study that lost a trial for good, so the strategy can propose a replacement or finish the study. With `rabbitmq`, the strategy consumer (A11) does that from the `trial.finished` event.
- The function writes its own events, so `pg_cron` can also call it where the host has it.

## Study API (A12)

Researcher calls carry a Supabase access token: `Authorization: Bearer <jwt>`. The API verifies it locally with `SUPABASE_JWT_SECRET` (HS256, audience `authenticated`, `exp` and `sub` required) and finds the caller's team in `members`. Until A15: one team per user (several teams gives `403`), and every query filters on the caller's team itself. A15 adds JWKS keys, roles and row-level security.

| Call | Behaviour |
| --- | --- |
| `POST /v1/studies` | Body as in Contract.md section 8. `201` with the study. The study and its first trials are stored in one transaction. |
| `GET /v1/studies?limit=&cursor=` | The team's studies, newest first. `limit` 1 to 200 (default 50). `{items, next_cursor}`; pass `next_cursor` back as `cursor`. |
| `GET /v1/studies/{id}` | One study with `trial_counts` and `best_metric`. Another team's study: `404`. |

Checks on create (`422 validation_error`):
- `search_space` must pass `Backend/search` validation. It may have at most 64 parameters and 1,000 choices per categorical, numbers up to 1e15 in magnitude, and at most 64 KB together with `strategy.config`.
- `dataset_ref.url` must be `https` with a host, at most 2,048 characters.
- `caps.max_gpu_hours` must be above 0.
- Strategy: only `random` for now (`tpe` and `llm` arrive with B12 and B13).
- `max_llm_tokens` is only allowed with `llm`.
- `image` must be a curated sandbox image. Default: the CPU or GPU image per `requirements`.
- `limits` at most 64 cpus, 512 GB and 24 hours per trial. Default: 2 cpus, 4 GB, 3600 s.
- `code_ref.upload_id` must be a UUID. It is stored as `{"kind": "storage", "path": "teams/<team_id>/uploads/<upload_id>/code.zip"}`, inside the caller's team, so another team's upload can never be named. The upload endpoint itself is A17.
- `seed` is optional. Without it a random seed is chosen and stored, so proposals can be replayed.

**Proposing trials.** `Backend/studies/proposals.py` keeps up to 8 trials per study `QUEUED` or `RUNNING`.
- It never exceeds `max_trials` (failed trials count).
- It stops proposing once the GPU seconds reported for the study reach `max_gpu_hours`. When nothing is left running, the study is `STOPPED_AT_CAP` with `stop_reason` `max_gpu_hours`. A16 moves this sum to `usage_ledger`.
- It calls `SearchStrategy.propose` with the trial history in insertion order (`trials.seq`).
- It inserts the trials with one `trial.queued` outbox row each.
- When nothing is running and nothing is left to propose, the study becomes `COMPLETED` with a `study.stopped` event.
- It runs when a study is created and after every stored result. With `EVENTS_MODE=inline` (the default) the API runs it after the result commits; with `rabbitmq` the strategy consumer (A11) will.
- It works from database state, so running it twice changes nothing.

### Stored study refs (for A12)

A claim builds the assignment from the study row, so `studies` only accepts refs a worker can use (migration `20261210140000_study_refs_claimable.sql`):

- `code_ref` must be `{"kind": "storage", "path": "<relative path, no '..'>"}`. `POST /v1/studies` receives `{"kind": "upload", "upload_id": ...}` (Contract.md section 8) and must resolve the upload to its storage path before inserting the study.
- `dataset_ref` must be `{"kind": "url", "url": ...}`.
- `limits` must have `cpus > 0`, `memory_gb > 0` and a positive whole `timeout_s`.

Anything else fails the insert with a check violation instead of breaking every later claim.

## Mock worker API

`Backend/mock/` answers every endpoint in Contract.md section 6 with fixed data and keeps no state. The worker's unit tests use it; a unit test checks that it publishes the same OpenAPI spec as the real API.

```
uv run python -m Backend.mock            # http://127.0.0.1:8000, docs at /docs
```

Point the worker at it with `JANUS_API_URL=http://127.0.0.1:8000`.

### Fixed values

| Name | Value |
| --- | --- |
| Enrolment token (for register) | `mock-enrolment-token` |
| Worker token (every other call) | `mock-worker-token` |
| `worker_id` returned by register | `11111111-1111-4111-8111-111111111111` |
| `trial_id` returned by claim | `22222222-2222-4222-8222-222222222222` |
| `study_id` | `33333333-3333-4333-8333-333333333333` |
| Current `attempt` of that trial | `2` |
| Lease length | 60 seconds from each claim or heartbeat |

### Rules, so every branch of the worker can be tested

| Request | Answer |
| --- | --- |
| Missing or wrong bearer token | `401 unauthorized` |
| Worker heartbeat with another `worker_id` | `403 forbidden` |
| Claim with `slots_free: 0` | `204`, immediately (the mock never blocks on `wait`) |
| Claim with `slots_free >= 1` | `200` with the fixed assignment |
| Claim with `wait` above 60 | `422 validation_error` |
| Trial call with `attempt` other than `2` | `409 stale_attempt` |
| Trial call on `44444444-4444-4444-8444-444444444444` | `409 lease_lost` |
| Trial call on any other trial ID | `404 not_found` |
| Upload URL with `size_bytes` over 50 MB, or a name with `/` or `..` | `422 validation_error` |
| Result `SUCCEEDED` without `metric` or `bundle`, or `FAILED` without `error` | `422 validation_error` |
| Any request | `X-Request-ID` echoed back, or a new one if missing or malformed |

The upload URL points at `PUT /mock-storage/...` on the mock, which accepts the bytes and discards them.

### Error shape

Every error is `{"error": {"code": "...", "message": "...", "request_id": "..."}}` and `request_id` equals the `X-Request-ID` response header.
