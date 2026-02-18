# Test Matrix

## Completed Tests

### Auth + Startup
- Researcher login via Supabase Auth: PASS
- Worker1 login via Supabase Auth: PASS
- Worker2 login via Supabase Auth: PASS
- Backend startup with configured env: PASS

### End-to-End Success Path
- Job submission (`/submit_job`): PASS
- Worker claim (`/get_job`): PASS
- Dataset download from public Google Drive: PASS
- `METRIC=<float>` parsing: PASS
- Job completion (`/complete_job`): PASS
- Credits increment (+15): PASS

### End-to-End Failure Path
- Invalid Drive URL download failure: PASS
- Auto-requeue behavior: PASS
- Terminal transition to `FAILED` at retry=3: PASS

### Dashboard/Presence
- `/dashboard/jobs`: PASS
- `/dashboard/workers`: PASS after timezone and idle-presence fixes

## Partially Covered / Remaining

- UI manual walkthrough in both Flet windows under prolonged load.
- `/recover_jobs` behavior demonstrated in a controlled stale-heartbeat scenario.
- Soak test for long-running multi-job queue.
- Security hardening tests (sandboxing deferred by design).
