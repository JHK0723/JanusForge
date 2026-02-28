# How To Run JanusForge End-to-End

This runbook starts the full stack locally:
- Backend API
- 2 worker clients (headless engine)
- Optional Flet frontend
- Researcher job submission

## 1. Prerequisites

- Python 3.14+ (or compatible with your local environment)
- `psql` (optional, only if you want to apply schema via CLI)
- Supabase project configured
- Valid Google Drive dataset link for successful runs

## 2. Install Dependencies

From repo root:

```bash
python -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

If your Python version cannot install pinned torch versions from `requirements.txt`, install compatible versions manually in `.venv`.

## 3. Configure Environment

Use `.env` in repo root. Required variables:

- `SUPABASE_URL`
- `SUPABASE_ANON_KEY`
- `DATABASE_URL`
- `SUPABASE_URI` (can match `DATABASE_URL`)
- `SUPABASE_SERVICE_KEY` (for backend; currently can be same as anon for demo)
- `GEMINI_API_KEY`
- `BACKEND_URL` (default in this project: `https://janusforge.zapdos.me`)
- `RESEARCHER_EMAIL`, `RESEARCHER_PASSWORD`
- `WORKER_EMAIL`, `WORKER_PASSWORD`
- `WORKER2_EMAIL`, `WORKER2_PASSWORD`
- `DEMO_DATASET_URL` (optional default)

## 4. Prepare Database Schema

Apply schema once (if not already applied):

```sql
-- run schema.sql contents in Supabase SQL editor
```

or CLI:

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f schema.sql
```

## 5. Create Supabase Auth Users

Create these users in Supabase Auth (Email/Password), and confirm email:

- `researcher01@test.com` / `DemoPass123!`
- `worker01@test.com` / `DemoPass123!`
- `worker02@test.com` / `DemoPass123!`

(Use your own values if you changed `.env`.)

## 6. Start Backend (Terminal 1)

```bash
cd Backend
set -a && source ../.env && set +a
../.venv/bin/uvicorn main:app --host https://janusforge.zapdos.me --port 8010
```

Health check:

```bash
curl -s https://janusforge.zapdos.me/health
```

## 7. Start Worker #1 (Terminal 2)

From repo root:

```bash
set -a && source .env && set +a
export WORKER_EMAIL="$WORKER_EMAIL"
export WORKER_PASSWORD="$WORKER_PASSWORD"
.venv/bin/python -m Engine.main
```

## 8. Start Worker #2 (Terminal 3)

From repo root:

```bash
set -a && source .env && set +a
export WORKER_EMAIL="$WORKER2_EMAIL"
export WORKER_PASSWORD="$WORKER2_PASSWORD"
.venv/bin/python -m Engine.main
```

## 9. Submit a Researcher Job (Terminal 4)

Use a **public Google Drive link** (Anyone with link):

```bash
set -a && source .env && set +a
.venv/bin/python scripts/demo_submit_job.py \
  --dataset-url "https://drive.google.com/file/d/<FILE_ID>/view?usp=sharing"
```

Or use `DEMO_DATASET_URL` from `.env`:

```bash
set -a && source .env && set +a
.venv/bin/python scripts/demo_submit_job.py
```

Distributed HPO submission (shared Optuna study across workers):

```bash
set -a && source .env && set +a
.venv/bin/python scripts/demo_submit_job.py \
  --code-file scripts/demo_pytorch.py \
  --hpo-trials 8 \
  --hpo-direction maximize
```

## 10. Verify Status

Jobs:

```bash
curl -s https://janusforge.zapdos.me/dashboard/jobs
```

Workers:

```bash
curl -s https://janusforge.zapdos.me/dashboard/workers
```

Expected flow:
- Job goes `PENDING -> IN_PROGRESS -> COMPLETED` on success.
- In distributed HPO mode, workers each execute child `HPO_TRIAL` jobs while one parent job tracks progress.
- Parent job stores the best metric and best hyperparameters when all trials complete.
- On failure, it auto-requeues up to 3 times, then becomes `FAILED`.

## 11. Optional: Run Frontends

From repo root:

```bash
.venv/bin/python -m Frontend.run_frontends
```

This opens one window with tabs:
- Researcher dashboard (jobs + roster, 3s refresh)
- Worker client UI (connect/disconnect and worker state)

## 12. Stop Services

- Press `Ctrl+C` in each worker terminal.
- Press `Ctrl+C` in backend terminal.
- Frontend launcher exits when windows close or `Ctrl+C`.

## Troubleshooting

- `supabase_key is required`: ensure `SUPABASE_SERVICE_KEY` is set.
- `/dashboard/workers` error: ensure latest code is pulled (timezone fix included).
- Job stuck/fails dataset download: use a real public Google Drive URL.
- Login fails: verify Auth users exist and emails are confirmed.
- `SUPABASE_URI missing`: set `SUPABASE_URI=$DATABASE_URL` in `.env`.
