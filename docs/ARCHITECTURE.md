# Architecture

## Components

- `Backend/`: FastAPI control plane for auth, job lifecycle, worker presence, and dashboards.
- `Engine/`: worker runtime that polls backend, downloads dataset, runs trials, and reports outcomes.
- `Frontend/`: Flet apps for researcher monitoring and worker control.
- `Supabase`: Auth + Postgres storage for `jobs` and `users`.

## Job Lifecycle

1. Researcher submits job via `POST /submit_job`.
2. Backend validates code with Gemini and enforces Google Drive dataset URL.
3. Job inserted as `PENDING`.
4. Worker polls `GET /get_job` and claims compatible pending job.
5. Worker downloads dataset to `workspace/job_<id>/`.
6. Worker runs trial script and parses `METRIC=<float>`.
7. Worker posts:
   - `POST /complete_job` on success, or
   - `POST /fail_job` on failure (auto-requeue until retry limit).

## Distributed HPO Mode

- Researcher can submit one HPO parent job plus N child trial jobs sharing one `optuna_study`.
- Workers claim child trial jobs independently and run one Optuna `ask/tell` trial each.
- Backend finalizes the parent when all child trials are terminal and stores the study best value/params.

## Worker Presence Model

Workers publish presence to backend (`/worker_presence`) with:

- online/participating flags
- current job id
- hardware summary
- periodic idle refresh

Researcher dashboard reads roster via `GET /dashboard/workers`.
