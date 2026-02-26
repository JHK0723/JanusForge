-- JanusForge / GridCampus current schema
-- Keep this file updated when backend/engine fields change.

create extension if not exists "pgcrypto";

create table if not exists public.users (
    username text primary key,
    credits integer not null default 0,
    total_jobs_run integer not null default 0,
    is_online boolean not null default false,
    is_participating boolean not null default false,
    last_seen timestamptz,
    cpu_cores integer,
    ram_gb integer,
    gpu_available boolean,
    vram_gb integer,
    current_job_id uuid
);

create table if not exists public.jobs (
    id uuid primary key default gen_random_uuid(),
    researcher_id text not null,
    code_string text not null,
    dataset_url text not null,
    dataset_size integer not null,
    vram_tag text not null check (vram_tag in ('LOW', 'HIGH')),
    optuna_study text not null,
    status text not null check (status in ('PENDING', 'IN_PROGRESS', 'COMPLETED', 'FAILED')),
    assigned_to text,
    last_heartbeat timestamptz,
    retry_count integer not null default 0,
    last_error text,
    created_at timestamptz not null default now(),
    completed_at timestamptz,
    result_metric double precision,
    result_summary text,
    result_artifacts jsonb
);

create index if not exists idx_jobs_status_created_at on public.jobs(status, created_at);
create index if not exists idx_jobs_assigned_to_status on public.jobs(assigned_to, status);
