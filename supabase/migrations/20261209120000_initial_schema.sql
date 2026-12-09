-- A2: initial schema (Contract.md sections 4 and 5).
--
-- Nine tables: teams, members, studies, trials, reproductions, workers, outbox,
-- events, usage_ledger. Every table except teams carries team_id; row-level
-- security on team_id is added by A15. There are no credits or balances.
--
-- Never edit this file after it is merged: write a new migration instead.

-- Needs Postgres 13 or later (gen_random_uuid is built in).

-- ---------------------------------------------------------------------------
-- Teams and membership
-- ---------------------------------------------------------------------------

create table teams (
    id                          uuid primary key default gen_random_uuid(),
    name                        text not null check (length(name) between 1 and 100),
    -- sha256 of the team's current enrolment token, used only by
    -- POST /v1/workers/register (Contract.md section 6). Rotating it stops new
    -- registrations; workers already registered keep their own tokens.
    enrolment_token_hash        text unique,
    enrolment_token_rotated_at  timestamptz,
    created_at                  timestamptz not null default now()
);

-- user_id is the Supabase auth user id. No foreign key to auth.users so the
-- schema also applies to plain Postgres (CI and self-hosted).
create table members (
    team_id     uuid not null references teams (id) on delete cascade,
    user_id     uuid not null,
    role        text not null default 'member' check (role in ('admin', 'member')),
    created_at  timestamptz not null default now(),
    primary key (team_id, user_id)
);

create index members_user_id_idx on members (user_id);

-- ---------------------------------------------------------------------------
-- Workers (Contract.md section 6). Workers hold a token, never DB credentials.
-- ---------------------------------------------------------------------------

create table workers (
    id                  uuid primary key default gen_random_uuid(),
    team_id             uuid not null references teams (id) on delete cascade,
    name                text not null check (length(name) between 1 and 100),
    -- {cpu_cores, ram_gb, gpus: [{index, name, vram_gb}]}
    hardware            jsonb not null,
    labels              jsonb not null default '{}'::jsonb,
    slots               integer not null check (slots >= 1),
    slots_free          integer not null default 0 check (slots_free >= 0),
    -- Matching columns derived from hardware, so claims can filter in SQL.
    cpu_cores           integer not null check (cpu_cores >= 1),
    ram_gb              numeric(10, 2) not null check (ram_gb >= 0),
    max_vram_gb         numeric(10, 2) not null default 0 check (max_vram_gb >= 0),
    gpu_count           integer not null default 0 check (gpu_count >= 0),
    -- sha256 of the worker token; the token itself is never stored.
    token_hash          text not null unique,
    last_heartbeat_at   timestamptz,
    revoked_at          timestamptz,
    created_at          timestamptz not null default now(),
    check (slots_free <= slots)
);

create index workers_team_id_idx on workers (team_id);

-- ---------------------------------------------------------------------------
-- Studies (Contract.md section 8)
-- ---------------------------------------------------------------------------

create table studies (
    id                   uuid primary key default gen_random_uuid(),
    team_id              uuid not null references teams (id) on delete cascade,
    created_by           uuid not null,
    name                 text not null check (length(name) between 1 and 200),
    status               text not null default 'ACTIVE'
                         check (status in ('ACTIVE', 'STOPPED_AT_CAP', 'COMPLETED', 'CANCELLED', 'FAILED')),
    -- Which cap stopped the study, when status is STOPPED_AT_CAP.
    stop_reason          text check (stop_reason in ('max_trials', 'max_gpu_hours', 'max_llm_tokens')),
    code_ref             jsonb not null,
    dataset_ref          jsonb not null,
    direction            text not null check (direction in ('minimize', 'maximize')),
    -- Meaning owned by Person B (Backend/search).
    search_space         jsonb not null,
    strategy_type        text not null check (strategy_type in ('random', 'tpe', 'llm')),
    strategy_config      jsonb not null default '{}'::jsonb,
    seed                 bigint not null default 0,
    -- Caps, enforced on the server before any trial is proposed.
    max_trials           integer not null check (max_trials >= 1),
    max_gpu_hours        numeric(12, 4) not null check (max_gpu_hours >= 0),
    max_llm_tokens       bigint not null default 0 check (max_llm_tokens >= 0),
    -- Requirements every trial of the study must fit.
    min_vram_gb          numeric(10, 2) not null default 0 check (min_vram_gb >= 0),
    min_ram_gb           numeric(10, 2) not null default 0 check (min_ram_gb >= 0),
    requires_gpu         boolean not null default false,
    image                text not null,
    -- {cpus, memory_gb, timeout_s}
    limits               jsonb not null,
    -- {mode: 'relative' | 'absolute', value}
    reproduce_tolerance  jsonb not null default '{"mode": "relative", "value": 0.02}'::jsonb,
    created_at           timestamptz not null default now(),
    finished_at          timestamptz,
    check ((status = 'STOPPED_AT_CAP') = (stop_reason is not null))
);

create index studies_team_created_idx on studies (team_id, created_at desc, id desc);

-- ---------------------------------------------------------------------------
-- Trials (Contract.md sections 5 and 6)
--
-- attempt is the fencing token: a claim increments it, and every worker call
-- must carry the current value. A RUNNING trial always has a worker and a lease.
-- ---------------------------------------------------------------------------

create table trials (
    id                uuid primary key default gen_random_uuid(),
    team_id           uuid not null references teams (id) on delete cascade,
    study_id          uuid not null references studies (id) on delete cascade,
    status            text not null default 'QUEUED'
                      check (status in ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED')),
    params            jsonb not null,
    seed              bigint not null,
    attempt           integer not null default 0 check (attempt >= 0),
    max_attempts      integer not null default 3 check (max_attempts >= 1),
    -- Copied from the study when the trial is inserted, so the claim query
    -- filters one table.
    min_vram_gb       numeric(10, 2) not null default 0,
    min_ram_gb        numeric(10, 2) not null default 0,
    requires_gpu      boolean not null default false,
    -- NO ACTION (checked at the end of the statement): a worker with trial
    -- history cannot be deleted on its own, so a RUNNING trial never loses its
    -- worker. Retire workers with workers.revoked_at instead. Deleting a whole
    -- team still cascades to both tables in one statement.
    worker_id         uuid references workers (id) on delete no action,
    lease_expires_at  timestamptz,
    queued_at         timestamptz not null default now(),
    started_at        timestamptz,
    finished_at       timestamptz,
    -- Outcome, written only by the API from a worker's report.
    metric            double precision,
    error             text,
    bundle            jsonb,
    gpu_seconds       numeric(14, 3) not null default 0 check (gpu_seconds >= 0),
    artifacts         jsonb not null default '[]'::jsonb,
    created_at        timestamptz not null default now(),
    check (status <> 'RUNNING'
           or (worker_id is not null and lease_expires_at is not null and attempt >= 1)),
    check (status = 'RUNNING' or lease_expires_at is null),
    check (attempt <= max_attempts)
);

-- Claim: a worker takes the oldest queued trial of its own team (A7).
create index trials_queued_idx on trials (team_id, queued_at, id) where status = 'QUEUED';
-- Reaper: running trials by lease expiry (A9).
create index trials_lease_idx on trials (lease_expires_at) where status = 'RUNNING';
create index trials_study_idx on trials (study_id, created_at);
create index trials_worker_idx on trials (worker_id) where status = 'RUNNING';

-- ---------------------------------------------------------------------------
-- Reproductions (Contract.md section 10). The re-run is an ordinary trial.
-- ---------------------------------------------------------------------------

create table reproductions (
    id                 uuid primary key default gen_random_uuid(),
    team_id            uuid not null references teams (id) on delete cascade,
    original_trial_id  uuid not null references trials (id) on delete cascade,
    rerun_trial_id     uuid not null unique references trials (id) on delete cascade,
    requested_by       uuid not null,
    status             text not null default 'QUEUED'
                       check (status in ('QUEUED', 'RUNNING', 'MATCHED', 'MISMATCHED', 'FAILED')),
    original_metric    double precision,
    rerun_metric       double precision,
    tolerance          jsonb not null,
    created_at         timestamptz not null default now(),
    finished_at        timestamptz,
    check (original_trial_id <> rerun_trial_id)
);

create index reproductions_original_idx on reproductions (original_trial_id);

-- ---------------------------------------------------------------------------
-- Outbox (Contract.md section 11). Written in the same transaction as the
-- state change; the relay publishes rows with published_at null.
-- ---------------------------------------------------------------------------

create table outbox (
    id            bigint generated always as identity primary key,
    event_id      uuid not null unique default gen_random_uuid(),
    team_id       uuid not null references teams (id) on delete cascade,
    routing_key   text not null check (routing_key in ('trial.queued', 'trial.finished', 'study.stopped')),
    -- The full event envelope as published.
    envelope      jsonb not null,
    occurred_at   timestamptz not null default now(),
    published_at  timestamptz,
    publish_attempts integer not null default 0 check (publish_attempts >= 0),
    last_error    text
);

create index outbox_pending_idx on outbox (id) where published_at is null;

-- ---------------------------------------------------------------------------
-- Events: append-only audit log. Rows are never updated; old rows may be
-- deleted by the retention job (A27).
-- ---------------------------------------------------------------------------

create table events (
    id           bigint generated always as identity primary key,
    event_id     uuid not null unique,
    team_id      uuid not null references teams (id) on delete cascade,
    type         text not null,
    study_id     uuid,
    trial_id     uuid,
    attempt      integer,
    worker_id    uuid,
    request_id   text,
    payload      jsonb not null default '{}'::jsonb,
    occurred_at  timestamptz not null default now()
);

create index events_team_time_idx on events (team_id, occurred_at desc);
create index events_trial_idx on events (trial_id) where trial_id is not null;
create index events_study_idx on events (study_id, occurred_at desc) where study_id is not null;

create function events_forbid_update() returns trigger
language plpgsql as $$
begin
    raise exception 'events is append-only: updates are not allowed';
end;
$$;

create trigger events_no_update
    before update on events
    for each row execute function events_forbid_update();

-- ---------------------------------------------------------------------------
-- Usage ledger (Contract.md section 4). One row per (trial, attempt, reason):
-- redelivering a message or finishing a trial twice cannot double-count.
-- ---------------------------------------------------------------------------

create table usage_ledger (
    id          bigint generated always as identity primary key,
    team_id     uuid not null references teams (id) on delete cascade,
    study_id    uuid not null references studies (id) on delete cascade,
    trial_id    uuid not null references trials (id) on delete cascade,
    attempt     integer not null check (attempt >= 1),
    reason      text not null check (reason in ('trial', 'gpu_seconds', 'llm_tokens')),
    amount      numeric(20, 4) not null check (amount >= 0),
    created_at  timestamptz not null default now(),
    constraint usage_ledger_once unique (trial_id, attempt, reason)
);

create index usage_ledger_study_idx on usage_ledger (study_id, reason);
