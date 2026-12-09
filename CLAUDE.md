# JanusForge: project rules for humans and agents

JanusForge pools a small team's own machines into one queue for ML experiments. There are no credits, payments or volunteer machines. Researchers submit a study; the server proposes trials; workers pull trials, run them in a sandbox and report metrics. This file is read by every agent. Keep it short and true.

## Architecture in one paragraph
- `Backend/`: FastAPI control plane. Postgres (Supabase) is the single source of job state. Workers never hold database credentials.
- `Backend/events/`: outbox relay and RabbitMQ consumers (results, usage ledger, strategy updates).
- `Backend/telemetry/`: logging and OpenTelemetry setup shared by every Python component.
- `Engine/`: the worker. Pulls work through the gateway, runs it through `sandbox/`, reports results and a reproducibility bundle.
- `sandbox/`: Docker runner for untrusted code.
- `Backend/search/`: server-side `SearchStrategy` (random, Optuna TPE, budgeted LLM).
- `web/`: React and TypeScript web app (replaces the old Flet `Frontend/`).
- `infra/`: Kong config (`gateway/`), RabbitMQ definitions, observability config, deploy files.
- `simulator/`, `tests/load/`: fake workers, load and chaos tests.
- `supabase/migrations/`: versioned SQL. The only place schema changes live.
- `docs/api/`: the OpenAPI contract between the two people. Changing it needs both to review.

Full plan: `docs/PLAN.md`. Agreement between the two people: `docs/Contract.md` (wins on any conflict). Task board: `docs/TEAM_TASKS.md`.

## Ownership (edit only your own paths)
| Path | Owner |
| --- | --- |
| `Backend/` (except `search/`), `supabase/migrations/`, `infra/`, `.github/`, `simulator/`, `tests/load/`, `docker-compose*.yml` | Person A |
| `Engine/`, `web/`, `sandbox/`, `Backend/search/` | Person B |
| `docs/Contract.md`, `docs/PLAN.md`, `CLAUDE.md`, `.claude/` | Both approve |
| `docs/api/`, `docs/events/` | Person A (B reviews) |
| `tests/` (except `tests/load/`) | Owner of the code under test |

## Hard rules
1. No secrets, keys or database URIs in code, tests, images or logs.
2. Worker code must not import a database client or read `SUPABASE_URI`.
3. Every worker call carries the `attempt` fencing token; the API rejects stale ones.
4. Usage is written only through `usage_ledger` (unique on trial_id, attempt, reason); there are no credits or balances anywhere.
5. Submitted code runs only inside the sandbox. Never run it with `subprocess` on the host.
6. Schema changes are new migration files; never edit a merged migration.
7. State changes that other components must hear about write an `outbox` row in the same transaction. Consumers must be idempotent.
8. Log with the shared JSON logger. Never log secrets, tokens or full submitted code. Never use trial_id or worker_id as a metrics label.
9. No direct commits to `main`. One branch per task: `agent/<task>` or `feat/<task>`.

## Commands (update when they change)
- Install: `uv sync`
- Lint: `ruff check . && ruff format --check .`
- Types: `mypy Backend Engine sandbox`
- Unit tests: `pytest tests/unit`
- Integration tests (needs Postgres, see `tests/README.md`): `pytest tests/integration`
- Run the API locally: `uvicorn Backend.main:app --reload`
- Run a worker locally: `python -m Engine`
- Whole local stack (Postgres, RabbitMQ, Kong, Prometheus, Loki, Grafana, API): `docker compose up`
- Web app: `cd web && npm ci && npm run dev`; tests: `npm test` and `npx playwright test`
- Grafana: http://localhost:3000 (dashboards load from `infra/observability/`)

These commands describe the target layout. Phase 1 creates the `pyproject.toml`, `web/` and the test folders; until then some will not work.

## Working with agents
- One agent per git worktree: `git worktree add ../jf-<task> -b agent/<task>`.
- At most 3 or 4 agents writing at once, never two on the same paths.
- Give each agent one acceptance check (a named test) as its definition of done.
- Run `security-reviewer` on any diff touching the sandbox, auth, uploads or caps.
- A human owner of the path reviews and merges every pull request.

## Definition of done for any change
Tests added or updated, checks above pass, docs updated if behaviour changed, no new TODO without an issue.
