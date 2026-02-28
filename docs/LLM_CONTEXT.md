# LLM Handoff Context

This document is intended for another coding model taking over this repository.

## Objective

JanusForge is a distributed job execution prototype:
- researchers submit code + dataset URL,
- workers claim jobs based on VRAM compatibility,
- workers run code and report metrics,
- backend tracks job lifecycle and worker credits.

## Source of Truth

- Runtime schema: `schema.sql`
- Backend behavior: `Backend/main.py`
- Worker runtime behavior: `Engine/job_watcher.py`, `Engine/trial_runner.py`, `Engine/worker_service.py`
- Frontend behavior: `Frontend/unified_app.py` (tabs for researcher + worker)

## Critical Contracts

1. Dataset URL contract:
- Only Google Drive URLs are accepted.
- Backend rejects non-Drive URLs in `POST /submit_job`.

2. Training output contract:
- Worker expects training code to print `METRIC=<float>` on stdout.
- Missing or invalid metric marks trial as failed.

3. Job retry contract:
- `POST /fail_job` increments retry count.
- Retries up to 3 attempts.
- At retry 3, status becomes `FAILED`.

4. Completion contract:
- `POST /complete_job` sets `COMPLETED` and awards +15 credits.
- `total_jobs_run` increments by 1.

5. Presence contract:
- Worker sends presence updates via `/worker_presence`.
- Idle presence is refreshed periodically to keep roster state accurate.

6. Distributed HPO contract:
- `POST /submit_job` may create one `HPO_PARENT` plus N `HPO_TRIAL` child jobs.
- Child trials share the same `optuna_study` and can be executed across multiple workers.
- Parent is finalized with best metric/params when all child trials are terminal.

## State Machines

### Job State

- `PENDING` -> `IN_PROGRESS` (claimed by worker)
- `IN_PROGRESS` -> `COMPLETED` (success)
- `IN_PROGRESS` -> `PENDING` (failed but retry_count < 3)
- `IN_PROGRESS` -> `FAILED` (retry_count >= 3)
- `IN_PROGRESS` -> `PENDING` via `/recover_jobs` for stale heartbeat jobs

### Worker Roster State (derived in `/dashboard/workers`)

- `OFFLINE`: stale or explicitly offline
- `PAUSED`: online but not participating
- `IDLE`: online + participating + no active job
- `BUSY`: online + participating + active job id

## Known Operational Assumptions

- Backend port: `8010` in current runbooks.
- Worker auth is Supabase email/password login.
- Frontend is open/no researcher auth gate (demo scope).
- Worker execution is intentionally unsandboxed (deferred).

## Common Failure Modes

- Supabase auth rate limits or broken auth rows can block logins.
- Invalid/private Drive URL causes download failures and retries to `FAILED`.
- If backend is down, workers keep polling and logging connection errors.
- If `SUPABASE_URI` is missing, trial runner cannot initialize Optuna.

## Fast Verification Checklist

1. Start backend.
2. Start two workers.
3. Submit job with valid Drive URL.
4. Confirm `PENDING -> IN_PROGRESS -> COMPLETED`.
5. Confirm worker credits increment.
6. Confirm roster shows worker transitions.
