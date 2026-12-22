-- A9: the lease reaper (PLAN.md flow step 5, Contract.md section 6).
--
-- A RUNNING trial whose lease has expired lost its worker (crash, network
-- loss, laptop lid). reap_expired_leases() takes up to p_limit of them, oldest
-- expiry first, with FOR UPDATE SKIP LOCKED, so several reapers (or a reaper
-- racing a heartbeat or a result) never block each other or reap a row twice.
--
-- * attempt < max_attempts: back to QUEUED with no worker and no lease. The old
--   worker's next call gets 409 lease_lost, or stale_attempt once the trial is
--   claimed again (attempt is the fencing token). queued_at is kept, so the
--   trial keeps its place in the queue. Event: trial.queued.
-- * attempt = max_attempts: FAILED with an error and finished_at. Event:
--   trial.finished, so the strategy can propose a replacement or finish the
--   study.
--
-- The outbox rows are written in the same transaction as the status change
-- (CLAUDE.md hard rule 7), with the Contract.md section 11 envelope that
-- Backend/events/outbox.py writes. So the function is complete on its own and
-- can also run from pg_cron where the host has it.

create function reap_expired_leases(p_limit integer default 500)
returns table (trial_id uuid, team_id uuid, study_id uuid, attempt integer, outcome text)
language plpgsql
volatile
set search_path = public, pg_temp
as $$
#variable_conflict use_column
declare
    r record;
    v_event_id uuid;
    v_key text;
    v_payload jsonb;
begin
    if p_limit is null or p_limit < 1 or p_limit > 10000 then
        raise exception 'p_limit must be between 1 and 10000, got %', p_limit
            using errcode = '22023';  -- invalid_parameter_value
    end if;

    for r in
        with expired as (
            select t.id, t.worker_id as lost_worker_id
            from trials t
            where t.status = 'RUNNING'
              and t.lease_expires_at < now()
            order by t.lease_expires_at, t.id
            limit p_limit
            for update of t skip locked
        )
        update trials t
        set status = case when t.attempt < t.max_attempts then 'QUEUED' else 'FAILED' end,
            worker_id = case when t.attempt < t.max_attempts then null else t.worker_id end,
            lease_expires_at = null,
            finished_at = case when t.attempt < t.max_attempts then null else now() end,
            error = case
                when t.attempt < t.max_attempts then t.error
                else format('lease expired on attempt %s of %s; no attempts left',
                            t.attempt, t.max_attempts)
            end
        from expired e
        where t.id = e.id
        returning t.id, t.team_id, t.study_id, t.attempt, t.status, t.metric, t.gpu_seconds,
                  e.lost_worker_id
    loop
        v_event_id := gen_random_uuid();
        if r.status = 'QUEUED' then
            v_key := 'trial.queued';
            v_payload := jsonb_build_object(
                'reason', 'lease_expired',
                'worker_id', r.lost_worker_id::text
            );
        else
            v_key := 'trial.finished';
            -- Same keys as the API's trial.finished payload, plus the reason.
            v_payload := jsonb_build_object(
                'status', 'FAILED',
                'metric', null,
                'gpu_seconds', r.gpu_seconds,
                'worker_id', r.lost_worker_id::text,
                'reason', 'lease_expired'
            );
        end if;

        insert into outbox (event_id, team_id, routing_key, envelope)
        values (
            v_event_id,
            r.team_id,
            v_key,
            jsonb_build_object(
                'event_id', v_event_id::text,
                'type', v_key,
                'occurred_at', to_char(now() at time zone 'UTC',
                                       'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"'),
                'request_id', '',
                'team_id', r.team_id::text,
                'study_id', r.study_id::text,
                'trial_id', r.id::text,
                'attempt', r.attempt,
                'payload', v_payload
            )
        );

        trial_id := r.id;
        team_id := r.team_id;
        study_id := r.study_id;
        attempt := r.attempt;
        outcome := case when r.status = 'QUEUED' then 'requeued' else 'failed' end;
        return next;
    end loop;
end;
$$;

comment on function reap_expired_leases(integer) is
    'A9: requeue RUNNING trials whose lease expired, or fail them after max_attempts; '
    'writes trial.queued / trial.finished outbox rows; returns one row per reaped trial.';
