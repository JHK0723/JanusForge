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
    job_kind text not null default 'SINGLE' check (job_kind in ('SINGLE', 'HPO_PARENT', 'HPO_TRIAL')),
    parent_job_id uuid references public.jobs(id) on delete cascade,
    optuna_study text not null,
    hpo_total_trials integer,
    hpo_completed_trials integer not null default 0,
    hpo_failed_trials integer not null default 0,
    hpo_direction text,
    status text not null check (status in ('PENDING', 'IN_PROGRESS', 'COMPLETED', 'FAILED')),
    assigned_to text,
    last_heartbeat timestamptz,
    retry_count integer not null default 0,
    last_error text,
    created_at timestamptz not null default now(),
    completed_at timestamptz,
    result_metric double precision,
    result_best_params jsonb,
    result_summary text,
    result_artifacts jsonb
);

alter table if exists public.jobs add column if not exists job_kind text;
alter table if exists public.jobs add column if not exists parent_job_id uuid;
alter table if exists public.jobs add column if not exists hpo_total_trials integer;
alter table if exists public.jobs add column if not exists hpo_completed_trials integer not null default 0;
alter table if exists public.jobs add column if not exists hpo_failed_trials integer not null default 0;
alter table if exists public.jobs add column if not exists hpo_direction text;
alter table if exists public.jobs add column if not exists result_best_params jsonb;

update public.jobs
set job_kind = coalesce(job_kind, 'SINGLE')
where job_kind is null;

alter table if exists public.jobs alter column job_kind set default 'SINGLE';

update public.jobs
set hpo_total_trials = coalesce(hpo_total_trials, 1)
where hpo_total_trials is null;

alter table if exists public.jobs alter column hpo_total_trials set default 1;

create index if not exists idx_jobs_status_created_at on public.jobs(status, created_at);
create index if not exists idx_jobs_assigned_to_status on public.jobs(assigned_to, status);
create index if not exists idx_jobs_parent_status on public.jobs(parent_job_id, status);
create index if not exists idx_jobs_kind_status_created on public.jobs(job_kind, status, created_at);
