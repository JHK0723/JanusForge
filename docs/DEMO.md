# JanusForge Demo Runbook

This is the exact flow for a live demo with:
- 1 researcher
- 2 workers
- backend API
- optional Flet dashboards

## Preconditions

- `.env` is configured (already done in this repo).
- Supabase Auth users exist and are confirmed:
  - `RESEARCHER_EMAIL` / `RESEARCHER_PASSWORD`
  - `WORKER_EMAIL` / `WORKER_PASSWORD`
  - `WORKER2_EMAIL` / `WORKER2_PASSWORD`
- `DEMO_DATASET_URL` points to a public Google Drive file.

## Terminal 1: Start Backend

```bash
cd Backend
set -a && source ../.env && set +a
../.venv/bin/uvicorn main:app --host https://janusforge.zapdos.me --port 8010
```

Optional quick check:

```bash
curl -s https://janusforge.zapdos.me/health
```

## Terminal 2: Start Worker #1

```bash
cd /home/zapdos/JanusForge
set -a && source .env && set +a
export WORKER_EMAIL="$WORKER_EMAIL"
export WORKER_PASSWORD="$WORKER_PASSWORD"
.venv/bin/python -m Engine.main
```

## Terminal 3: Start Worker #2

```bash
cd /home/zapdos/JanusForge
set -a && source .env && set +a
export WORKER_EMAIL="$WORKER2_EMAIL"
export WORKER_PASSWORD="$WORKER2_PASSWORD"
.venv/bin/python -m Engine.main
```

## Terminal 4 (Optional UI): Start Flet Apps

```bash
cd /home/zapdos/JanusForge
set -a && source .env && set +a
.venv/bin/python -m Frontend.run_frontends
```

This opens:
- Researcher dashboard (job list + worker roster, refresh every 3s)
- Worker client app (participation/status view)

## Terminal 5: Submit Researcher Job

```bash
cd /home/zapdos/JanusForge
set -a && source .env && set +a
.venv/bin/python scripts/demo_submit_job.py
```

Expected response:

```text
{'job_id': '...', 'vram_tag': 'LOW|HIGH', 'status': 'submitted'}
```

Distributed HPO demo (recommended for hyperparameter showcase):

```bash
cd /home/zapdos/JanusForge
set -a && source .env && set +a
.venv/bin/python scripts/demo_submit_job.py \
  --code-file scripts/demo_pytorch.py \
  --hpo-trials 8 \
  --hpo-direction maximize
```

## What To Show During Demo

1. Job appears in dashboard as `PENDING`, then `IN_PROGRESS`.
2. One worker accepts the job.
3. Worker log shows dataset download + `METRIC=<float>` output.
4. For HPO, multiple workers each claim `HPO_TRIAL` jobs from the same Optuna study.
5. Parent HPO job moves to `COMPLETED` with best metric + best params in researcher results.
6. Worker credits increment (+15).
7. Worker roster shows live status updates.

## Live Verification Commands

```bash
curl -s https://janusforge.zapdos.me/dashboard/jobs
curl -s https://janusforge.zapdos.me/dashboard/workers
```

## Failure-Path Demo (Optional)

Submit with an invalid/private Drive URL to show:
- automatic retries
- requeue behavior
- final `FAILED` after 3 attempts

## Shutdown

- `Ctrl+C` in worker terminals
- `Ctrl+C` in backend terminal
- Close the Flet window or `Ctrl+C` in frontend terminal
