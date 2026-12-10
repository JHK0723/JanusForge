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
