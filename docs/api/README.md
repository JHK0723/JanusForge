# API contract

`openapi.json` is generated from the FastAPI app and committed. Never edit it by hand:

```
uv run python -m Backend.tools.export_openapi          # regenerate
uv run python -m Backend.tools.export_openapi --check  # CI: fail if stale
```

Request and response models live in `Backend/api/worker_schemas.py`. Changing them changes this file and needs both people to review (Contract.md section 2).

## Mock worker API (until task A8)

`Backend/mock/` answers every endpoint in Contract.md section 6 with fixed data and keeps no state. Build and test the worker against it.

```
uv run python -m Backend.mock            # http://127.0.0.1:8000, docs at /docs
```

Point the worker at it with `JANUS_API_URL=http://127.0.0.1:8000`.

### Fixed values

| Name | Value |
| --- | --- |
| Enrolment token (for register) | `mock-enrolment-token` |
| Worker token (every other call) | `mock-worker-token` |
| `worker_id` returned by register | `11111111-1111-4111-8111-111111111111` |
| `trial_id` returned by claim | `22222222-2222-4222-8222-222222222222` |
| `study_id` | `33333333-3333-4333-8333-333333333333` |
| Current `attempt` of that trial | `2` |
| Lease length | 60 seconds from each claim or heartbeat |

### Rules, so every branch of the worker can be tested

| Request | Answer |
| --- | --- |
| Missing or wrong bearer token | `401 unauthorized` |
| Worker heartbeat with another `worker_id` | `403 forbidden` |
| Claim with `slots_free: 0` | `204`, immediately (the mock never blocks on `wait`) |
| Claim with `slots_free >= 1` | `200` with the fixed assignment |
| Claim with `wait` above 60 | `422 validation_error` |
| Trial call with `attempt` other than `2` | `409 stale_attempt` |
| Trial call on `44444444-4444-4444-8444-444444444444` | `409 lease_lost` |
| Trial call on any other trial ID | `404 not_found` |
| Upload URL with `size_bytes` over 50 MB, or a name with `/` or `..` | `422 validation_error` |
| Result `SUCCEEDED` without `metric` or `bundle`, or `FAILED` without `error` | `422 validation_error` |
| Any request | `X-Request-ID` echoed back, or a new one if missing or malformed |

The upload URL points at `PUT /mock-storage/...` on the mock, which accepts the bytes and discards them.

### Error shape

Every error is `{"error": {"code": "...", "message": "...", "request_id": "..."}}` and `request_id` equals the `X-Request-ID` response header.
