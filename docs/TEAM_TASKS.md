# JanusForge: Team Tasks

Status: draft v0.1. Precedence: `Contract.md`, then `PLAN.md`, then this file. Each person edits only their own section. Update a task's status in the same pull request that finishes it.

Status values: `todo`, `doing`, `review`, `done`, `cut`.

## Who is who

| | Person A: Platform Lead | Person B: Runtime and Product Lead |
| --- | --- | --- |
| Mission | Make the server side correct, observable and deployable | Make the worker safe and the product pleasant to use |
| Owns | `Backend/` (except `search/`), `supabase/migrations/`, `infra/`, `.github/`, compose files, `simulator/`, `tests/load/`, `docs/api/`, `docs/events/`, `docs/RUNBOOK.md` | `Engine/`, `sandbox/`, `web/`, `Backend/search/`, worker install docs |
| Agents they run | `db-engineer`, `api-engineer`, `messaging-engineer`, `observability-engineer`, `devops-engineer`, `load-test-engineer` | `worker-engineer`, `sandbox-engineer`, `search-engineer`, `frontend-engineer` |
| Shared agents | `architect`, `test-engineer`, `security-reviewer`, `docs-writer`, used by whoever owns the path being changed | |
| Never edits | `Engine/`, `sandbox/`, `web/`, `Backend/search/` | `Backend/` (except `search/`), `supabase/migrations/`, `infra/`, `.github/`, `simulator/`, `tests/load/` |
| Reviews | Every pull request of B | Every pull request of A |

## How a task runs

1. Pick the next `todo` task in your section whose "Needs" are met. Set it to `doing`.
2. Create a worktree and branch: `git worktree add ../jf-<task-id> -b agent/<task-id>`.
3. Start the named agent with the task text and its "Done when" check as the acceptance test.
4. Run the checks in `CLAUDE.md`. Open a pull request: one task, its test, the task ID in the title.
5. The other person reads and approves it. Run `security-reviewer` first for sandbox, auth, upload and cap changes. CI must pass.
6. Merge, set the task to `done`, and note anything discovered as a new task or a contract question.

Run at most three or four agents at once, never two on the same paths. Work on tasks of the same person in the same phase in any order unless "Needs" says otherwise.

## Handoffs between A and B

Each row is the only place one person depends on the other. The blocked person builds against the stub and does not edit the other's paths.

| What | Provider | Consumer | Stub until the real one exists | Real one lands in |
| --- | --- | --- | --- | --- |
| Worker API (register, claim, heartbeat, result, upload URL) | A | B | A1 mock server implementing `Contract.md` section 6 | A8 |
| OpenAPI spec and generated client | A | B | A1 publishes `docs/api/openapi.json` with the mock; B generates the client from it | A8, A12 |
| `StudyView`, `TrialView` and `SearchStrategy` call site | B defines types and interface | A calls it | B4 lands the interface and a random strategy early in phase 2 | B4 |
| Reproducibility bundle format | B produces | A stores and compares | `Contract.md` section 10 | B10 and A17 |
| Live stream endpoint | A | B | B polls the list endpoints | A13 |
| Sandbox runner | B | B only | none needed | B8 |
| Metrics and log fields | A | B (worker uses the shared logger) | A5 publishes the logger module early in phase 1 | A5 |

---

# Person A: Platform Lead

Mission: the server is correct under concurrency and failure, can be seen into, and deploys itself.

## Phase 1: Foundation

| ID | Task | Done when | Agent | Needs | Status |
| --- | --- | --- | --- | --- | --- |
| A1 | Repo scaffolding and mock worker API | `pyproject.toml` with `uv`, Ruff, mypy, pytest layout; a mock server answers every endpoint in `Contract.md` section 6 with fixed data; `docs/api/openapi.json` committed | `devops-engineer`, `api-engineer` | none | done |
| A2 | Initial migrations | One migration creates `teams`, `members`, `studies`, `trials`, `reproductions`, `workers`, `outbox`, `events`, `usage_ledger` with the unique ledger key; applies cleanly to an empty database in CI | `db-engineer` | A1 | done |
| A3 | Remove the credit system | Credit columns, endpoints and the +15 award are gone from the backend; tests confirm nothing reads a balance | `api-engineer`, `db-engineer` | A2 | todo |
| A4 | CI pipeline | `ci.yml` runs lint, types, unit tests, migration check and image build on every pull request | `devops-engineer` | A1 | todo |
| A5 | Shared logger | `Backend/telemetry` provides the JSON logger with the required fields from `Contract.md` section 13; a test checks a sample line | `observability-engineer` | A1 | todo |
| A6 | Local stack | `docker compose up` starts Postgres, RabbitMQ, Kong, Prometheus, Loki, Grafana and the API; README has the steps | `devops-engineer` | A1 | todo |

**Gate for phase 1 (shared with B):** stack boots, CI is green, B's worker runs against the mock.

## Phase 2: Reliable core

| ID | Task | Done when | Agent | Needs | Status |
| --- | --- | --- | --- | --- | --- |
| A7 | SQL claim function | One function claims with `FOR UPDATE SKIP LOCKED`, matches requirements, sets lease and increments `attempt`; a concurrency test with many parallel claims never hands a trial out twice | `db-engineer` | A2 | todo |
| A8 | Real worker API | Endpoints in `Contract.md` section 6 replace the mock; fencing returns `stale_attempt` and `lease_lost`; claim long-polls up to `wait` | `api-engineer` | A7 | todo |
| A9 | Lease reaper | A `reap_expired_leases()` SQL function requeues expired leases and fails trials after the retry limit; the consumers service calls it on a timer; a test kills a lease and sees the requeue | `db-engineer` | A7 | todo |
| A10 | Outbox, relay and queues | State changes write `outbox` rows in the same transaction; the relay publishes with confirms; `infra/rabbitmq/definitions.json` loads; consumers are idempotent on `event_id` | `messaging-engineer` | A2 | todo |
| A11b | Inline events mode | `EVENTS_MODE=inline` runs the same handlers inside the API process after commit and from a periodic trigger; the same tests pass in both modes | `messaging-engineer` | A11 | todo |
| A11 | Results consumer and dead-letter | `trial.finished` is processed; a message that always fails ends in the dead-letter queue after capped retries | `messaging-engineer` | A10 | todo |
| A12 | Study API and strategy call site | `POST /v1/studies`, list and read work; the consumer calls `SearchStrategy.propose` to insert trials | `api-engineer` | A8, B4 | todo |
| A12b | Worker simulator | `simulator/` runs N fake workers that claim, heartbeat and report, with configurable failure | `load-test-engineer` | A8 | todo |

**Gate:** a crashed simulated worker's trial finishes on another worker, with no manual step.

## Phase 3: Safe runtime

| ID | Task | Done when | Agent | Needs | Status |
| --- | --- | --- | --- | --- | --- |
| A13 | Live stream | `GET /v1/stream` sends trial and study events as server-sent events, team-scoped | `api-engineer`, `messaging-engineer` | A10 | todo |
| A14 | Gateway | Kong config in `infra/gateway/kong.yml` routes `/v1`, adds request IDs, rate limits, CORS for the web origin only | `devops-engineer` | A6 | todo |
| A15 | Auth, roles and row-level security | JWTs verified locally; `admin` and `member` roles; row-level security by `team_id`; a test proves one team cannot read another's rows; worker enrolment tokens work | `api-engineer`, `db-engineer` | A8 | todo |
| A16 | Usage ledger and caps | A consumer writes `usage_ledger` once per trial attempt and enforces caps; a study stops at a cap and reports which one; redelivery changes nothing | `messaging-engineer`, `api-engineer` | A11 | todo |
| A17 | Signed uploads and size caps | Upload URL endpoint issues short-lived signed URLs; size limit enforced; artifacts and bundle stored privately | `api-engineer` | A8 | todo |
| A18 | Security review pass | `security-reviewer` run on A14 to A17; blocking findings fixed | `security-reviewer` | A14-A17 | todo |

**Gate (shared with B):** a sandboxed run is shown live in the web app.

## Phase 4: Observe and agents

| ID | Task | Done when | Agent | Needs | Status |
| --- | --- | --- | --- | --- | --- |
| A19 | Telemetry | OpenTelemetry in the API and consumers; `request_id` propagates through the gateway, outbox events and worker calls; metrics from `Contract.md` section 13 exposed at `/metrics` | `observability-engineer` | A5, A14 | todo |
| A20 | Dashboards and alerts | Grafana JSON and Prometheus rules in `infra/observability/`; dashboards for fleet, queue, latency, leases, usage against caps, dead letters; alert fires when the dead-letter queue is not empty | `observability-engineer` | A19 | todo |
| A21 | Reproduce backend | `POST /v1/trials/{id}/reproduce` queues a re-run from the bundle; the result is marked `MATCHED` or `MISMATCHED` using the tolerance | `api-engineer` | A12, B10 | todo |
| A22 | Hosted demo deploy | A merge to `main` builds the image, applies migrations to the free Supabase project, deploys the API to Cloud Run in scale-to-zero mode with inline events, publishes the web build, syncs dashboards and runs a smoke test. If a billing account turns out to be required, deploy the demo profile to a team-owned machine instead | `devops-engineer` | A4 | todo |

**Gate:** a budgeted agent run is reproduced and visible in Grafana.

## Phase 5: Ship

| ID | Task | Done when | Agent | Needs | Status |
| --- | --- | --- | --- | --- | --- |
| A23 | Load test | 50 simulated workers and 10,000 queued trials meet p95 claim under 100 ms; numbers attached to the pull request | `load-test-engineer` | A12b | todo |
| A24 | Chaos test | Random worker kills, a broker outage and an API restart end with every trial finished and no manual step | `load-test-engineer` | A23 | todo |
| A25 | Tagged release | A version tag builds images and publishes release notes; rollback tested once | `devops-engineer` | A22 | todo |
| A27 | Free-tier hygiene | A retention job prunes sent outbox rows and old events to stay under 500 MB; a scheduled workflow calls the demo API every few days so the free Supabase project does not pause; metrics stay low-cardinality | `db-engineer`, `devops-engineer` | A22 | todo |
| A26 | Runbook | `docs/RUNBOOK.md` explains each dashboard, each alert, and the first three steps for each | `docs-writer` | A20 | todo |

**Gate (shared with B):** load and chaos tests pass.

---

# Person B: Runtime and Product Lead

Mission: the worker never trusts submitted code with the host, and the product is something a student wants to open on a phone.

## Phase 1: Foundation

| ID | Task | Done when | Agent | Needs | Status |
| --- | --- | --- | --- | --- | --- |
| B1 | Worker config and cleanup | One settings module with the names in `Contract.md` section 12; all use of `SUPABASE_URI` and database clients removed from `Engine/`; the duplicate `Engine/__init__.py` content and unused modules (`execution_pool.py`, `job_manager.py`) removed once nothing imports them | `worker-engineer` | none | todo |
| B2 | Worker against the mock | The worker registers, claims, heartbeats and reports against A1's mock; unit tests cover the protocol including `stale_attempt` handling | `worker-engineer` | A1 | todo |
| B3 | Web app shell | `web/` with Vite, React, TypeScript (strict), Tailwind, router, TanStack Query; Supabase sign-in; client generated from `docs/api/openapi.json`; empty study list at phone and desktop width; Vitest runs in CI | `frontend-engineer` | A1 | todo |

**Gate (shared with A):** stack boots, CI is green, the worker runs against the mock.

## Phase 2: Reliable core

| ID | Task | Done when | Agent | Needs | Status |
| --- | --- | --- | --- | --- | --- |
| B4 | SearchStrategy interface and random strategy | `Backend/search/` has the types and protocol from `Contract.md` section 9 and a seeded random strategy; tests show determinism and that proposals stay inside the search space | `search-engineer` | none | todo |
| B5 | Hardware detection and slots | All GPUs, RAM and CPU detected without importing torch; slots computed from the hardware and `JANUS_MAX_SLOTS`; unit tests with fake hardware | `worker-engineer` | B1 | todo |
| B6 | Long polling and lease handling | Worker long-polls with jittered backoff; stops and discards a trial on `stale_attempt` or `lease_lost`; heartbeats while running | `worker-engineer` | A8 | todo |
| B7 | Submit and list in the web app | A researcher can submit a study and see the study list and detail from the web app (polling for now) | `frontend-engineer` | A12 | todo |

**Gate:** a crashed worker's trial finishes elsewhere (checked with the simulator and then with two real workers).

## Phase 3: Safe runtime

| ID | Task | Done when | Agent | Needs | Status |
| --- | --- | --- | --- | --- | --- |
| B8 | Docker sandbox | `sandbox/` runs a trial with network off, capabilities dropped, no-new-privileges, read-only root, limits, a non-root user, a timeout and only the allowed environment; escape tests (read env, open a socket, write outside the workspace, fork bomb, exceed memory) all fail safely | `sandbox-engineer` | B5 | todo |
| B9 | Wire the sandbox into the worker | The worker runs every trial only through the sandbox; no `subprocess` of submitted code on the host | `worker-engineer` | B8 | todo |
| B10 | Reproducibility bundle | The worker captures every field in `Contract.md` section 10 and sends it with the result | `worker-engineer` | B9 | todo |
| B11 | Signed upload | The worker uploads artifacts through signed URLs; an upload failure reports `FAILED`, never `SUCCEEDED` | `worker-engineer` | A17 | todo |
| B12 | TPE strategy | Optuna TPE behind `SearchStrategy`, server side; tests with a toy objective show it beats random on average | `search-engineer` | B4 | todo |
| B13 | Live trial view | The study detail page updates from the stream; result comparison chart; loading, empty and error states | `frontend-engineer` | A13 | todo |
| B14 | Remove the old UI | `Frontend/` (Flet) removed once the web app covers submit, list and detail | `frontend-engineer` | B13 | todo |

**Gate (shared with A):** a sandboxed run is shown live in the web app.

## Phase 4: Observe and agents

| ID | Task | Done when | Agent | Needs | Status |
| --- | --- | --- | --- | --- | --- |
| B15 | LLM strategy | Behind the same interface; provider chosen by `LLM_PROVIDER` (`ollama` by default, `gemini` free tier optional); stays inside the caps; invalid proposals are rejected and logged; falls back to TPE after repeated bad proposals; prompts never contain secrets or full datasets | `search-engineer` | B12, A16 | todo |
| B16 | Reproduce in the UI | A reproduce button on a trial shows `MATCHED` or `MISMATCHED` with both metrics | `frontend-engineer` | A21 | todo |
| B17 | Fleet view and usage | A fleet page lists workers and hardware; study pages show usage against caps | `frontend-engineer` | A15 | todo |
| B18 | Responsive and accessible polish | Keyboard navigation, labels, contrast, no information by colour alone; Playwright checks run at phone and desktop width | `frontend-engineer` | B17 | todo |
| B19 | Worker uses the shared logger | Worker logs follow `Contract.md` section 13; trial stdout is uploaded as a size-capped artifact, not shipped as logs | `worker-engineer` | A5 | todo |

**Gate:** a budgeted agent run is reproduced.

## Phase 5: Ship

| ID | Task | Done when | Agent | Needs | Status |
| --- | --- | --- | --- | --- | --- |
| B20 | End-to-end tests | Playwright covers sign in, submit a study, watch it finish, reproduce a trial | `frontend-engineer`, `test-engineer` | B16 | todo |
| B21 | One-command worker install | `pipx` or `uv tool install` plus one command registers a worker with an enrolment token; README for workers explains Docker as a prerequisite | `worker-engineer`, `docs-writer` | B9 | todo |
| B22 | Real-world sweep | Run a real sweep of the team's own on two or more machines; write what was missing as new tasks or contract questions | both | B21, A25 | todo |

**Gate (shared with A):** load and chaos tests pass.

---

## Shared tasks

| ID | Task | Owner | Status |
| --- | --- | --- | --- |
| S1 | Settle the open questions in `Contract.md` section 15 | A proposes, B approves; done before phase 1 ends | todo |
| S2 | Decide the open decisions in `PLAN.md` section 10 (licence, whether to host a demo, default LLM provider) and recheck the free-tier limits in section 12 before relying on them | Both | todo |
| S3 | Gate demos and the one-paragraph note for each phase | Both | todo |
| S4 | Keep this file honest: mark `cut` for anything dropped under the cut order in `PLAN.md` | Each in their own section | todo |
