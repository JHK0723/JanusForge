# Schema Notes

Canonical SQL: `schema.sql`

## Tables

### `public.users`

Key fields used by runtime:
- `username` (worker id, matches Supabase Auth user id)
- `credits`
- `total_jobs_run`
- `is_online`
- `is_participating`
- `last_seen`
- `current_job_id`
- hardware metadata: `cpu_cores`, `ram_gb`, `gpu_available`, `vram_gb`

### `public.jobs`

Key fields used by runtime:
- `id`
- `researcher_id`
- `code_string`
- `dataset_url`
- `dataset_size`
- `vram_tag` (`LOW`/`HIGH`)
- `optuna_study`
- `status` (`PENDING`/`IN_PROGRESS`/`COMPLETED`/`FAILED`)
- `assigned_to`
- `last_heartbeat`
- `retry_count`
- `last_error`
- `created_at`

## Auth Tables

Supabase Auth is used for JWT and worker/researcher login:
- `auth.users`
- `auth.identities`

Do not manually mutate Auth rows unless recovery is necessary; prefer Supabase Auth UI/API.
