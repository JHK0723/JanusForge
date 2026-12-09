# JanusForge: MVP Plan

Status: draft v0.1. Precedence if documents disagree: `Contract.md` first, then this file, then `TEAM_TASKS.md`.

JanusForge is an open-source, self-hosted system that pools a small team's own machines into one queue, runs every experiment in a sandbox with a full record of how it ran, and lets search agents work within hard caps. There are no credits, payments or marketplace.

## 1. Why this project

Students, labs and small companies often have a few scattered machines: a desktop GPU, a lab box, some laptops, an occasional rented GPU. Common problems:

- Sweeps run by hand over SSH and tmux, with results copied into spreadsheets.
- No record of which code, data and seed produced a number, so results are hard to reproduce.
- Agent-driven loops (autoresearch style) run unattended with no cap on trials, GPU-hours or LLM tokens, and no audit trail.

**What it does**

1. One shared queue. A worker installs with one command, declares its hardware and takes only the trials it can run. Crashes are recovered automatically.
2. Reproducible by default. Each trial runs in a sandbox and records code hash, image digest, dataset hash, seed, parameters and library versions. A reproduce action re-runs a trial from its bundle and reports whether the metric matches within tolerance.
3. Budgeted search. Random, TPE and an LLM strategy propose trials under hard caps on trials, GPU-hours and LLM tokens, and every proposal is logged.
4. Live fleet view. A responsive web app and Grafana dashboards show machines, queue, throughput, usage and failures.

**Prior art.** ClearML, Weights & Biases Sweeps, Ray Tune, SkyPilot, Determined and Slurm cover parts of this and some are mature. JanusForge does not claim to beat them. It aims to be lighter (Postgres plus one API, no Kubernetes or Slurm) and to make caps and audit trails for agent-driven search first-class.

**Honest verdict.** A sound engineering project with a real pain point behind it. Demand is unproven. The cheapest test is to run the team's own sweeps on it early and ask a few students or labs to try it.

**Not doing.** A public volunteer network, credits, payouts or verification of untrusted machines. Rented GPUs cost roughly $0.3 to $0.5 an hour on public marketplaces, and a volunteer network has no workers or researchers at the start. Workers are trusted: the sandbox protects against buggy code and keeps runs reproducible, but it is not a defence against a malicious worker owner.

## 2. Current state of the code (verified by reading the repo)

The happy path works end to end, but it is a demo. Findings:

| Area | Finding | Where |
| --- | --- | --- |
| Crash recovery | `/recover_jobs` exists but nothing calls it and it has no role check. Jobs of a dead worker stay `IN_PROGRESS`. It compares a naive datetime against `utcnow()`. | `Backend/main.py` |
| Worker secrets | `trial_runner.py` requires `SUPABASE_URI` and the trial subprocess inherits `os.environ.copy()`. Submitted code can read the database URI. | `Engine/trial_runner.py` |
| Sandbox | Submitted code runs as `python train.py` on the host. | `Engine/trial_runner.py` |
| Safety check | The LLM classifier embeds submitted code in its own prompt and accepts `"SAFE: YES" in text`, so the code can instruct the checker. | `Backend/main.py` |
| Claiming | `get_job` selects, takes the first row, then updates. VRAM matching is one binary `>= 6` test. Hardware detection reads GPU 0 only. | `Backend/main.py`, `Engine/hardware.py` |
| Credits | Read-modify-write on a balance. The credit system is removed entirely by this plan. | `Backend/main.py` |
| Auth | Every request calls `supabase.auth.get_user(token)`, one network hop per call. | `Backend/auth.py` |
| Dashboards | `/dashboard/jobs` and `/dashboard/workers` are open and unpaginated; the UI polls every 3 seconds. `/job_status` returns `select("*")` to any signed-in user. | `Backend/main.py` |
| Uploads | `job_result` does `await file.read()` with no size cap into a public bucket. | `Backend/main.py` |
| Result integrity | The worker prints an upload failure and still calls `complete_job`. | `Engine/job_watcher.py` |
| HPO search | The search space is hardcoded, and `study.ask()` / `tell()` runs on the worker against the database. | `Engine/trial_runner.py` |
| Dead code | `Engine/__init__.py` duplicates `worker_service.py`. `execution_pool.py`, `job_manager.py`, `Frontend/researcher_app.py`, `Frontend/client_app.py` are unused. | `Engine/`, `Frontend/` |
| Tests | About 547 lines, mostly scripts that call a live URL. No unit tests, no CI. | `Backend/tests`, `Engine/tests` |

Kept: the job model idea, heartbeats, retry counts, artifact extension whitelist, Optuna study creation.

## 3. Architecture

```
Web app (React) --HTTPS--> Kong gateway --> FastAPI control plane --> Postgres (Supabase)
Worker agent ----pull----> Kong gateway -->        |                   studies, trials, workers,
   |                                               |                   usage ledger, events, outbox
   v                                               v
Docker sandbox                              outbox relay --> RabbitMQ --> consumers
                                                                         (results, ledger, strategy)
Every component --> OpenTelemetry --> Prometheus, Loki, Grafana, Alertmanager
Artifacts: worker --signed URL--> Supabase Storage
```

- Postgres is the single source of truth. Claim, lease and usage accounting happen in one transaction.
- The API writes each state change and an `outbox` row in one transaction. A relay publishes it to RabbitMQ; consumers process it with acknowledgements and dead-letter queues. If the broker is down, events wait and workers fall back to polling.
- Events run in one of two modes with the same handlers: `rabbitmq` (full stack) or `inline` (hosted demo, no broker). The mode is the `EVENTS_MODE` setting.
- Workers never hold database credentials. They talk only to the API through the gateway.
- Search runs on the server behind a `SearchStrategy` interface. Optuna runs only there.

**Trial lifecycle**

1. Submitting a study creates it with its caps; the strategy proposes parameters and seeds; trials are inserted as `QUEUED` with an outbox row.
2. The relay publishes "work available", which wakes matching long-polling workers.
3. A worker claims. A SQL function picks the oldest queued trial whose requirements fit with `FOR UPDATE SKIP LOCKED`, sets a lease and increments `attempt`.
4. The worker runs the trial in the sandbox and heartbeats. Every call carries `attempt` as a fencing token; older attempts are rejected.
5. If a lease expires, the reaper (a SQL function run on a timer by the consumers service; `pg_cron` only if the host has it) requeues the trial or fails it after the retry limit.
6. On success the API stores the metric and bundle and writes a "trial finished" outbox row.
7. A consumer adds usage to the ledger. If the study is within its caps, the strategy proposes the next trials; otherwise the study stops and says which cap was hit.
8. A researcher can reproduce any finished trial; the re-run is queued like any other and compared with the original.

**Reliability and scale measures**

- Atomic claim with `SKIP LOCKED`; leases plus fencing tokens; transactional outbox; idempotent consumers; unique-keyed usage ledger.
- Caps checked on the server before any trial is proposed.
- Gateway rate limits and request IDs; local JWT verification; team-scoped row-level security.
- Paginated APIs with live updates (SSE) instead of 3-second polling; long polling with jittered backoff for workers.
- Signed upload URLs and size caps.
- JSON logs with request, study, trial, attempt and worker IDs on every line; OpenTelemetry; metrics and alerts from the first deploy.
- Configuration through environment variables only.

**Targets, proven by a worker simulator and a load test:** about 50 concurrent workers, 10,000 queued trials, p95 claim latency under 100 ms. A chaos run that kills random workers and stops the broker for a while must finish every trial with no manual step.

## 4. Tech stack and why

| Piece | Why |
| --- | --- |
| Python 3.12, `uv` | One language for backend and worker; the ML ecosystem is Python |
| FastAPI + Pydantic v2 | Async, typed models, generated OpenAPI that agents and tests can read |
| Postgres via Supabase | Transactions give atomic claims, leases, ledger and outbox in one place; Auth and Storage already integrated |
| RabbitMQ | Acknowledgements, retries and dead-letter queues for slow, retryable work |
| Kong (DB-less) | One edge for TLS, rate limits, request IDs and routing, configured from a file |
| Optuna | Mature samplers behind `SearchStrategy`, server side only |
| LLM client | Lets a strategy reason over past results, under hard caps with a TPE fallback. Provider is a setting: a local open model through Ollama by default, or the Gemini API free tier |
| Docker (rootless) | Isolation between jobs, a fixed environment per trial, limits on CPU, memory and processes |
| React 18, TypeScript, Vite, TanStack Query, Tailwind | Responsive web UI with live data |
| structlog, OpenTelemetry, Prometheus, Loki, Grafana, Alertmanager | One log format, traces, metrics, dashboards and alerts as code |
| pytest, Ruff, mypy, Vitest, Playwright | Quality gates for humans and agents |
| GitHub Actions | CI/CD, free for public repositories |
| Cloud Run free tier, Firebase Hosting | Optional hosted demo that stays inside free limits (section 8) |
| k6 or Locust | Turns the scale target into a number |

Every piece is free or open source; section 12 lists the limits. At about 50 workers, Postgres alone could run the whole system. RabbitMQ and Kong are included to practise decoupling and edge control, and each sits behind an interface so it can be removed. They are the first things to cut.

## 5. MVP scope and definition of done

The MVP is done when a small team can install it on its own machines with one command, run a budgeted search from a phone or laptop, reproduce any result, lose a worker without losing a trial, and watch the fleet in Grafana.

**In scope:** versioned migrations; SQL claim, leases, fencing, reaper; RabbitMQ with outbox, relay, consumers, dead-letter queues; Kong in front of the API; hardware-aware matching and multiple slots; one-command worker install; random, TPE and budgeted LLM search; caps on trials, GPU-hours and LLM tokens; reproducibility bundle and reproduce action; hardened Docker sandbox; local JWT verification, team roles, team-scoped paginated APIs; signed uploads; structured logging, OpenTelemetry, Grafana dashboards and alerts as code; responsive React app; worker simulator, load and chaos tests; CI and a hosted demo.

**Out of scope:** public volunteer network, credits, payouts, verification of untrusted machines; defence against a malicious worker owner; automatic start and stop of rented GPUs; splitting one training run across machines; gVisor or Firecracker; Kubernetes, Kafka, a service mesh, multi-region; a native mobile app.

**Definition of done**

- [ ] Killing a worker mid-trial results in the trial running again on another worker, with no manual call.
- [ ] Two workers claiming at once never receive the same trial (concurrency test).
- [ ] A stale worker reporting after reassignment is rejected.
- [ ] Redelivering the same message, or finishing the same trial twice, changes the usage ledger once.
- [ ] With the broker stopped, submitted work still runs and events are delivered after it returns.
- [ ] A study stops proposing trials when any cap is reached and says which one.
- [ ] Any trial can be reproduced from its bundle, and the result says whether the metric matched within tolerance.
- [ ] Submitted code cannot read the worker's environment, reach the network or write outside its workspace.
- [ ] A worker holds no database credentials.
- [ ] One trial ID finds every log line for it across API, consumers and worker in Grafana.
- [ ] Grafana shows queue depth, claim latency, lease expiries, usage against caps and dead-letter count; an alert fires when the dead-letter queue is not empty.
- [ ] The web app works at phone and desktop width, and a browser test covers submit-to-result.
- [ ] The load test meets the targets.
- [ ] Every pull request runs lint, type checks and tests; a merge to `main` deploys the demo.
- [ ] Every dependency and service is free or open source, and `PLAN.md` section 12 matches reality.
- [ ] The team has run a real sweep of its own on two or more machines and written down what was missing.
- [ ] A new contributor can run the full stack with one command and follow the README.

## 6. Phases and gates

There are no calendar dates. Work moves to the next phase when the gate is met. Each gate ends with a short demo and a written note on what was cut or learned. Task detail is in `TEAM_TASKS.md`.

| Phase | Person A (platform) | Person B (runtime and UI) | Gate |
| --- | --- | --- | --- |
| 1 Foundation | Schema, CI, local stack, mock claim API | Worker config, worker against the mock, React shell | Stack boots, CI is green |
| 2 Reliable core | SQL claim, leases, outbox, queue, real worker endpoints | Hardware slots, random search, submit UI | A crashed worker's trial finishes elsewhere |
| 3 Safe runtime | Gateway, auth, usage ledger and caps, signed uploads, live stream | Sandbox, bundle, TPE, live UI | A sandboxed run is shown live |
| 4 Observe and agents | Logging, telemetry, Grafana, reproduce backend, demo deploy | LLM strategy, reproduce UI, responsive polish, fleet view | A budgeted agent run is reproduced |
| 5 Ship | Load and chaos tests, release, runbook | End-to-end tests, worker packaging | Load and chaos tests pass |

## 7. Team, agents and coordination

Two people: **Person A, Platform Lead** (control plane, data, messaging, observability, infrastructure) and **Person B, Runtime and Product Lead** (worker, sandbox, search, web app). Who owns what is in `Contract.md`; the task list is in `TEAM_TASKS.md`.

- **Agents.** Fourteen Claude Code subagents, each limited to one set of paths (see the agent kit in `.claude/agents/`). Each person runs agents only on their own paths, in separate git worktrees, with at most three or four writing at once.
- **Coordination.** The two people coordinate; there is no coordinator agent. Subagents cannot spawn other subagents, so whoever runs a session acts as the coordinator for it: read `TEAM_TASKS.md`, pick the next tasks that touch different paths, give each agent one acceptance check, and update the task board when its pull request merges.
- **Review is the bottleneck.** Agents write fast and reading is slow. Every pull request is one task with its acceptance test, and the other person approves every one. Nobody merges agent output they have not read. The `security-reviewer` agent is run on sandbox, auth and upload changes and its findings feed the human review.
- **Trunk-based.** Short branches, no direct pushes to `main`, CI must pass, `CODEOWNERS` routes review.
- **Tools.** The agent files are written for Claude Code. Antigravity and similar tools can follow `CLAUDE.md` as plain instructions.

## 8. Hosting and CI/CD

Everything is free. There are two ways to run it.

- **Full stack, self-hosted (the real product).** `docker compose up` on any machine the team owns starts Postgres, RabbitMQ, Kong, Prometheus, Loki, Grafana, the API and the consumers. Workers run on the team's own machines. No cloud account is needed.
- **Hosted demo (optional, free tier only).** A lighter profile for a public link:
  - API on Google Cloud Run in request-based, scale-to-zero mode, within its monthly free allowance. Events run in `inline` mode (`EVENTS_MODE=inline`): the same handlers run inside the API process after the commit and from a periodic trigger, so no always-on consumer or RabbitMQ is needed. No Kong, because Cloud Run already provides HTTPS and the API keeps its own rate limits.
  - One hosted Supabase free project for Postgres, Auth and Storage.
  - Web app on Firebase Hosting (Spark plan) or Cloudflare Pages.
  - Dashboards on Grafana Cloud Free, fed by OpenTelemetry. Cardinality rules keep active series well under its limit.
  - Workers still run on the team's own machines and connect to the demo API.
  - Not yet checked: whether Cloud Run and Artifact Registry need a billing account on file even for free usage. If a card is a blocker, run the demo profile on a team-owned machine instead.

**Pipeline** (GitHub Actions, free because the repository is public):

- **Pull request:** Ruff, mypy, unit and integration tests against throwaway Postgres and RabbitMQ containers, migration check on an empty database, config validation for Kong, Prometheus and Grafana, web lint, type check and tests, container build.
- **Merge to `main`:** build the image, `supabase db push` to the hosted project, deploy the API to Cloud Run, publish the web build, sync dashboards and alerts, run a smoke test through the simulator.
- **Version tag:** build images and publish release notes; the demo deploys from `main` only.
- **Keep-alive:** a scheduled workflow calls the demo API every few days so the free Supabase project does not pause after a week of inactivity.
- **Rollback:** redeploy the previous image tag; migrations are additive.

## 9. Risks

| Risk | Mitigation |
| --- | --- |
| Too much stack for two people | One Compose file, each piece behind an interface, cut order below |
| Reviewing agent output becomes the bottleneck | Small single-task pull requests, acceptance tests, the other person approves every one |
| No real demand | Run your own sweeps early, ask a few students or labs, write down what was missing |
| Sandbox weaker than assumed | Rootless Docker, no network, dropped capabilities, read-only root, limits, curated images; workers are trusted by design |
| Broker outage | Outbox keeps events; workers fall back to polling |
| Duplicate or poisoned messages | Idempotent consumers, unique-keyed ledger, dead-letter queue with an alert |
| LLM strategy overspends or loops | Hard caps, TPE fallback, every proposal logged; local model by default |
| Conflicts between people or agents | Path ownership, `CODEOWNERS`, one worktree per agent, `Contract.md` |
| Free-tier limits hit (database 500 MB, 10,000 metric series, Cloud Run allowance) | Prune sent outbox rows and old events, cap artifact size at 50 MB, low-cardinality metrics, scale to zero, and fall back to the self-hosted stack |
| Free-tier terms change | Everything runs self-hosted without any vendor; hosted pieces are replaceable |

**Cut order if work runs long:** LLM strategy first, then tracing, then Kong (the API keeps its own limits), then RabbitMQ (use `inline` events mode everywhere).

## 10. Open decisions

- [ ] Open-source licence: MIT or Apache-2.0.
- [ ] Whether the hosted demo is worth doing, once the billing-account question in section 8 is answered.
- [ ] Docker as a hard prerequisite for workers.
- [ ] Default LLM provider: a local model through Ollama, or the Gemini API free tier.
- [ ] Whether the Gemini safety classifier stays as an advisory check or is removed.

## 11. Later work

Automatic start and stop of rented GPUs with a spend cap; shared experiment memory between studies; a public volunteer mode with redundant result verification, only if there is real demand; gVisor or Firecracker isolation; a native mobile app.

## 12. Cost: free tiers and open source only

Checked against each vendor's own pages in December 2026; free tiers change, so recheck before relying on one.

| Piece | Cost | Limits that matter here |
| --- | --- | --- |
| Python, FastAPI, Pydantic, Optuna, React and its libraries, pytest, Ruff, mypy, Vitest, Playwright | Free, open source | none |
| Postgres, RabbitMQ, Kong (DB-less), Prometheus, Loki, Grafana, OpenTelemetry, k6 or Locust | Free, open source, run from containers | none |
| Docker Engine | Free | Docker Desktop has its own licence terms for larger companies; use Docker Engine on Linux if in doubt |
| Supabase (hosted demo only) | Free plan | 2 active projects, 500 MB database each, 1 GB file storage with a 50 MB upload limit, 5 GB egress, projects pause after a week of inactivity |
| Cloud Run (hosted demo only) | Free allowance each month | Request-based free allowance of 2 million requests, 180,000 vCPU-seconds and 360,000 GiB-seconds. An always-on service or a minimum instance is billed outside it, so the demo scales to zero |
| Firebase Hosting (Spark) | Free | 10 GB storage and 10 GB transfer a month, no billing account needed; the site is disabled if transfer runs out |
| Grafana Cloud Free (hosted demo only) | Free | 10,000 active metric series, 50 GB logs, 14 days retention, 3 users |
| GitHub Actions | Free for public repositories | Private repositories get a monthly allowance of about 2,000 Linux minutes |
| LLM provider | Local open model through Ollama is free; the Gemini API has a free tier | Gemini limits vary by model and are shown in Google AI Studio; check its data-use terms before sending private data |
| Coding agents used to build the project (Claude Code, Antigravity and similar) | Their own plans, outside the product | Not covered by this plan |

**Changed because they were not free:** an always-on Cloud Run consumer service (replaced by `inline` events mode in the demo, and the real consumers in the self-hosted stack); a managed RabbitMQ provider (replaced by the container; CloudAMQP's free plan deletes instances idle for two months); staging and production Supabase projects (the free plan allows two active projects, so the demo uses one); `pg_cron` (availability on the free plan not confirmed, replaced by a reaper function on a timer).
