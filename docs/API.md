# API Reference (Demo)

Base URL: `https://janusforge.zapdos.me`

## Public / Open

- `GET /health`
- `GET /dashboard/jobs`
- `GET /dashboard/workers`

## Authenticated (Bearer Supabase JWT)

- `POST /submit_job`
- `POST /register_worker`
- `GET /get_job`
- `POST /heartbeat`
- `POST /complete_job`
- `POST /fail_job`
- `POST /recover_jobs`
- `GET /job_status`
- `GET /worker_status`
- `POST /worker_presence`

## Key Behaviors

- Dataset URL is restricted to Google Drive URLs.
- `get_job` enforces VRAM compatibility (`LOW`/`HIGH` tags).
- `fail_job` retries up to 3 attempts, then marks `FAILED`.
- `submit_job` supports distributed HPO via `hpo_enabled`, `hpo_n_trials`, and `hpo_direction`.
- In HPO mode, workers consume child trial jobs while backend finalizes parent job best metric/params.
