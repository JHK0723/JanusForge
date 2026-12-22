-- A10: which consumer has already handled which event (Contract.md section 11).
--
-- Delivery is at least once, so the same event can reach a consumer twice. A
-- consumer inserts its receipt in the same transaction as its work: a second
-- delivery finds the receipt and does nothing, and a failed transaction leaves
-- no receipt behind. One row per consumer, because trial.finished goes to
-- several queues and each must handle it once.
--
-- event_id has no foreign key: outbox rows are pruned after they are sent (A27),
-- and receipts must outlive any message still waiting in a queue.

create table event_receipts (
    consumer     text not null check (length(consumer) between 1 and 100),
    event_id     uuid not null,
    team_id      uuid not null references teams (id) on delete cascade,
    processed_at timestamptz not null default now(),
    primary key (consumer, event_id)
);

create index event_receipts_team_idx on event_receipts (team_id);
-- For the retention job (A27).
create index event_receipts_time_idx on event_receipts (processed_at);
