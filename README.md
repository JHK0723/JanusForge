# JanusForge

JanusForge is a distributed ML job system with three main parts:

- `Backend/`: FastAPI service for auth-protected job submission, worker registration, status APIs, and recovery logic.
- `Engine/`: worker runtime that polls jobs from Supabase, downloads datasets, runs Optuna trial processes, and sends heartbeats.
- `Frontend/`: Flet control center UI with researcher and worker tabs.

## Docs

- `docs/HOWTORUN.md`: full setup and execution instructions.
- `docs/DEMO.md`: live demo script (terminal-by-terminal).
- `docs/ARCHITECTURE.md`: component and lifecycle overview.
- `docs/API.md`: endpoint reference.
- `docs/ENVIRONMENT.md`: `.env` variable reference.
- `docs/STATUS.md`: current scope completion status.
- `docs/LLM_CONTEXT.md`: high-signal handoff context for coding agents/LLMs.
- `docs/SCHEMA.md`: runtime schema notes and table contracts.
- `docs/TEST_MATRIX.md`: what has been tested vs still pending.
- `docs/KNOWN_ISSUES.md`: current caveats and deferred risks.

## Repository Layout

- `Backend/main.py`: API endpoints and job lifecycle transitions.
- `Backend/auth.py`: Supabase JWT validation (`Authorization: Bearer <token>`).
- `Backend/database.py`: Supabase client initialization.
- `Engine/worker_loop.py`: worker startup orchestration.
- `Engine/job_watcher.py`: polling loop, compatibility check, lock/acquire, execution launch.
- `Engine/execution_pool.py`: multiprocessing pool for trials.
- `Engine/trial_runner.py`: Optuna-backed trial execution loop.
- `Engine/dataset_handler.py`: dataset download/extract into workspace.
- `Frontend/unified_app.py`: single control center with `Researcher` and `Worker` tabs.
- `schema.sql`: tracked database schema definition.

## High-Level Flow

1. Researcher submits code and dataset metadata to `POST /submit_job`.
2. Backend runs Gemini classification (`SAFE` + `VRAM` tag).
3. Backend inserts a `PENDING` job in Supabase (`jobs` table).
4. Engine worker logs in with Supabase Auth and polls backend `GET /get_job`.
5. Backend assigns a `PENDING` job atomically (`status=IN_PROGRESS`, `assigned_to=<worker>`).
6. Worker downloads dataset to `workspace/job_<job_id>/`.
7. Worker runs one Optuna trial and parses `METRIC=<float>` from training stdout.
8. Worker heartbeat thread updates `last_heartbeat` periodically.
9. Worker reports completion via `POST /complete_job` (awards credits), or failure via `POST /fail_job` (auto-requeue up to 3 retries).

Distributed HPO mode is also supported:
- researcher submits an HPO parent with `hpo_n_trials`,
- backend fans out child trial jobs,
- workers run trial subsets against the shared Optuna study,
- backend finalizes parent with best metric + best params.

## Backend API

Base URL example: `https://janusforge.zapdos.me`

- `GET /health`: service health (`{"status":"ok"}`).
- `POST /submit_job`: submit a job after Gemini safety check.
- `POST /register_worker`: ensure worker user row exists in `users`.
- `GET /get_job`: assign next compatible `PENDING` job.
- `POST /heartbeat`: update `last_heartbeat` for assigned in-progress job.
- `POST /complete_job`: mark job `COMPLETED` and add worker credits (`+15`).
- `POST /fail_job`: mark job failed attempt and auto-requeue until retry limit.
- `POST /submit_job` additionally accepts distributed HPO fields: `hpo_enabled`, `hpo_n_trials`, `hpo_direction`.
- `POST /recover_jobs`: move stale `IN_PROGRESS` jobs back to `PENDING`.
- `GET /job_status`: returns all jobs.
- `GET /worker_status`: returns active job for one worker.

Most endpoints require Supabase JWT auth via bearer token.

## Environment Variables

Create a root `.env` file with at least:

- `SUPABASE_URL`
- `SUPABASE_SERVICE_KEY` (Backend)
- `SUPABASE_ANON_KEY` (used in login/integration scripts)
- `SUPABASE_URI` (PostgreSQL DSN used by Optuna in `trial_runner.py`)
- `GEMINI_API_KEY`
- `DATABASE_URL` (referenced by backend env test)
- `DATASET_URL` (optional fallback when no dataset URL passed to downloader)
- `BACKEND_URL` (Engine + demo script, default `https://janusforge.zapdos.me`)
- `WORKER_EMAIL`, `WORKER_PASSWORD` (Engine login)
- `RESEARCHER_EMAIL`, `RESEARCHER_PASSWORD` (demo submit script login)
- `DEMO_DATASET_URL` (optional default for demo submit script)

## Installation

From repository root:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

For CUDA PyTorch builds, follow the note in `requirements.txt`:

```bash
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu121
```

## Running Backend

`Backend/main.py` uses local imports (`from database import ...`), so start it from `Backend/`:

```bash
cd Backend
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

## Running Engine Worker

From repository root:

```bash
python Engine/main.py
```

Worker identity comes from Supabase Auth user ID after login.

## Running Frontends (Single Command)

From repository root:

```bash
python -m Frontend.run_frontends
```

This launches one control-center window with:
- Researcher tab (job submission + roster/jobs auto-refresh every 3s).
- Worker tab (connect/disconnect control and live runtime state).

## Demo Job Submission Script

```bash
python scripts/demo_submit_job.py --dataset-url "https://drive.google.com/..."
```

Optional:

```bash
python scripts/demo_submit_job.py --dataset-url "https://drive.google.com/..." --code-file ./train_payload.py
```

## Data Model (Inferred)

`jobs` table fields used in code:

- `id`
- `researcher_id`
- `code_string`
- `dataset_url`
- `dataset_size`
- `vram_tag` (`LOW` or `HIGH`)
- `optuna_study`
- `status` (`PENDING`, `IN_PROGRESS`, `COMPLETED`)
- `assigned_to`
- `last_heartbeat`
- `created_at` (used for ordering in backend assignment flow)

`users` table fields used:

- `username`
- `credits`
- `total_jobs_run`
- `is_online`
- `is_participating`
- `last_seen`
- `current_job_id`
- `cpu_cores`
- `ram_gb`
- `gpu_available`
- `vram_gb`

Canonical schema file: `schema.sql`.

## Tests

Test files are mostly script-style integration checks under:

- `Backend/tests/`
- `Engine/tests/`

Examples:

```bash
python Backend/tests/test_full_backend.py
python Engine/tests/test_worker.py
```

These rely on a running backend/Supabase setup and valid credentials in `.env`.

## Current Implementation Notes

- Backend enforces Google Drive URLs only for datasets.
- Worker execution expects submitted code to print `METRIC=<float>`.
- Failed jobs are auto-requeued up to 3 attempts; then marked `FAILED`.
