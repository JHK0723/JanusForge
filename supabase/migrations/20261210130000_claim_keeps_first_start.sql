-- A7 follow-up (review on #10): trials.started_at means when the trial FIRST
-- started. A re-claim after a requeue (attempt >= 2) keeps the original value
-- instead of overwriting it, so started_at - queued_at is the wait for a first
-- worker. Each attempt's own start and finish times live in the
-- reproducibility bundle (Contract.md section 10), written by the worker.
--
-- Same function as 20261210120000_claim_trial.sql except that one line;
-- merged migrations are never edited (CLAUDE.md hard rule 6).

create or replace function claim_trial(p_worker_id uuid, p_lease_seconds integer default 60)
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
        started_at = coalesce(t.started_at, now())
    from picked
    where t.id = picked.id
    returning t.*;
end;
$$;

comment on function claim_trial(uuid, integer) is
    'A7: atomically claim the oldest fitting QUEUED trial for a worker (SKIP LOCKED); '
    'returns the trial row or nothing.';
