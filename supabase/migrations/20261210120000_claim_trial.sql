-- A7: atomic trial claim (docs/PLAN.md "How it works", step 3; Contract.md sections 5 and 6).
--
-- claim_trial(worker_id, lease_seconds) hands the calling worker at most one
-- trial, in one statement:
--   * only trials of the worker's own team,
--   * only QUEUED trials of ACTIVE studies that still have an attempt left,
--   * only trials whose requirements fit the worker's hardware,
--   * oldest first (queued_at, then id),
--   * FOR UPDATE SKIP LOCKED, so concurrent claims never return the same row
--     and never wait on each other,
-- then sets RUNNING, the worker, a lease, started_at, and increments attempt
-- (the fencing token every later worker call must carry).
--
-- It returns the claimed trials row, or no row when nothing fits. A revoked or
-- unknown worker gets no row. Slot accounting and long-polling stay in the API
-- (A8); the API authenticates the worker token before calling this.

create function claim_trial(p_worker_id uuid, p_lease_seconds integer default 60)
returns setof trials
language plpgsql
volatile
set search_path = public, pg_temp
as $$
declare
    w workers%rowtype;
begin
    if p_lease_seconds is null or p_lease_seconds < 1 or p_lease_seconds > 3600 then
        raise exception 'lease_seconds must be between 1 and 3600, got %', p_lease_seconds
            using errcode = '22023';  -- invalid_parameter_value
    end if;

    select * into w from workers where id = p_worker_id and revoked_at is null;
    if not found then
        return;
    end if;

    return query
    with picked as (
        select t.id
        from trials t
        join studies s on s.id = t.study_id
        where t.team_id = w.team_id
          and t.status = 'QUEUED'
          and t.attempt < t.max_attempts
          and s.status = 'ACTIVE'
          and t.min_ram_gb <= w.ram_gb
          and t.min_vram_gb <= w.max_vram_gb
          and (not t.requires_gpu or w.gpu_count > 0)
        order by t.queued_at, t.id
        limit 1
        for update of t skip locked
    )
    update trials t
    set status = 'RUNNING',
        worker_id = w.id,
        attempt = t.attempt + 1,
        lease_expires_at = now() + make_interval(secs => p_lease_seconds),
        started_at = now()
    from picked
    where t.id = picked.id
    returning t.*;
end;
$$;

comment on function claim_trial(uuid, integer) is
    'A7: atomically claim the oldest fitting QUEUED trial for a worker (SKIP LOCKED); '
    'returns the trial row or nothing.';
