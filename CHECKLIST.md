# GridCampus Demo P0 Checklist

Only must-have items for a live, end-to-end demo are included below.

## Core End-to-End Functionality

- [ ] Standardize worker flow to one path:
  - Use backend APIs for assignment, heartbeat, completion (`/get_job`, `/heartbeat`, `/complete_job`), or
  - Fully commit to direct Supabase path.
  - Remove mixed-mode behavior.
- [ ] Implement authenticated worker operation (JWT/token handling) if backend API path is used.
- [ ] Ensure full lifecycle works in one run:
  - submit job -> claim job -> download dataset -> run trials -> mark complete -> award credits.
- [ ] Automatically call completion when execution finishes successfully.
- [ ] Handle execution failure state cleanly (mark failed/requeue policy for demo).

## Execution Correctness

- [ ] Replace placeholder trial result (`0.5`) with real metric reporting into Optuna.
- [ ] Ensure job runner can terminate and release job tracking state (`active_pools` cleanup).
- [ ] Add minimal workspace cleanup after run (at least on success).

## Data + Config Reliability

- [ ] Align environment/config keys across backend and engine (`SUPABASE_*`, DB URI naming).
- [ ] Confirm required `jobs` and `users` schema fields exist and match code assumptions.
- [ ] Add one setup doc/script so another machine can run demo without guessing config.

## Security + Safety (Minimum Demo Bar)

- [ ] Add minimum execution guardrails for untrusted code (basic sandbox/container or strict runtime restrictions).
- [ ] Validate dataset URL/input constraints to block obviously unsafe inputs.

## Demo Readiness

- [ ] Provide one reproducible demo script/runbook:
  - start backend,
  - start worker(s),
  - submit sample job,
  - show job progress,
  - show completion + credit increase,
  - show Optuna trial updates.
- [ ] Run at least one multi-worker dry run before final demo.
