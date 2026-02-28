# Environment Variables

Required in `.env`:

- `SUPABASE_URL`
- `SUPABASE_ANON_KEY`
- `SUPABASE_SERVICE_KEY`
- `DATABASE_URL`
- `SUPABASE_URI`
- `GEMINI_API_KEY`
- `BACKEND_URL`
- `RESEARCHER_EMAIL`
- `RESEARCHER_PASSWORD`
- `WORKER_EMAIL`
- `WORKER_PASSWORD`
- `WORKER2_EMAIL`
- `WORKER2_PASSWORD`
- `DEMO_DATASET_URL` (recommended)

Notes:

- `SUPABASE_URI` should point to the same Postgres DB as `DATABASE_URL`.
- Distributed HPO requires `SUPABASE_URI`/`DATABASE_URL` to be valid for shared Optuna study storage.
- For demo simplicity, `SUPABASE_SERVICE_KEY` may be aligned with anon key if backend permissions allow it.
