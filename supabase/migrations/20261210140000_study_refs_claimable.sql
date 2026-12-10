-- Studies store only refs a worker can use (review note on #14, for A12).
--
-- POST /v1/studies receives code_ref as {"kind": "upload", "upload_id": ...}
-- (Contract.md section 8), but a claim hands the worker
-- {"kind": "storage", "path": ...} (section 6, TrialAssignment.code_ref).
-- The study API (A12) must turn the upload into its storage path before it
-- inserts the study. These checks make that a rule of the table: a study the
-- claim could not turn into an assignment is refused at insert time, instead
-- of every claim on it failing later.
--
-- The same goes for dataset_ref ({"kind": "url", "url": ...}) and limits
-- ({cpus > 0, memory_gb > 0, timeout_s a positive integer}), which the claim
-- also reads. Each test is wrapped in CASE so a wrong JSON type is a check
-- failure, never a cast error.

alter table studies
    add constraint studies_code_ref_is_storage check (
        case
            when jsonb_typeof(code_ref) = 'object'
             and code_ref->>'kind' = 'storage'
             and jsonb_typeof(code_ref->'path') = 'string'
            then length(code_ref->>'path') between 1 and 1024
             -- A relative path inside the bucket: no leading slash, no '..' part.
             and code_ref->>'path' !~ '^/'
             and code_ref->>'path' !~ '(^|/)\.\.(/|$)'
            else false
        end
    ),
    add constraint studies_dataset_ref_is_url check (
        case
            when jsonb_typeof(dataset_ref) = 'object'
             and dataset_ref->>'kind' = 'url'
             and jsonb_typeof(dataset_ref->'url') = 'string'
            then length(dataset_ref->>'url') between 1 and 2048
            else false
        end
    ),
    add constraint studies_limits_are_positive check (
        case
            when jsonb_typeof(limits) = 'object'
             and jsonb_typeof(limits->'cpus') = 'number'
             and jsonb_typeof(limits->'memory_gb') = 'number'
             and jsonb_typeof(limits->'timeout_s') = 'number'
            then (limits->>'cpus')::numeric > 0
             and (limits->>'memory_gb')::numeric > 0
             and (limits->>'timeout_s')::numeric > 0
             and (limits->>'timeout_s')::numeric = trunc((limits->>'timeout_s')::numeric)
            else false
        end
    );
