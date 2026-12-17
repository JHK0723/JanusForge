-- A12: a stable insertion order for trials.
--
-- Trials proposed together are inserted in one transaction, so they share
-- created_at (now() is the transaction start) and "order by created_at, id"
-- falls back to random UUIDs. A strategy must get the same history in the same
-- order every time (Contract.md section 9: propose is deterministic for the
-- same inputs), so the history is read in seq order.
--
-- Adding an identity column numbers existing rows; new rows get the next value.

alter table trials add column seq bigint generated always as identity;

create index trials_study_seq_idx on trials (study_id, seq);
