# JanusForge Worker Guide

The JanusForge worker agent (`janus-worker`) claims trials from the control plane, runs each trial inside an isolated Docker sandbox, and reports metrics, artifacts, and reproducibility bundles.

## Prerequisite: Docker

**Docker is required.** The worker never executes submitted training code on the host machine—every trial runs inside a hardened container (`--network none`, `--cap-drop ALL`, `--read-only`, non-root user, CPU/RAM/PID/timeout limits).

- **Linux:** Install Docker Engine and ensure your user can reach `/var/run/docker.sock` (or run `docker info` without `sudo`).
- **Windows / macOS:** Install Docker Desktop and make sure the daemon is running.
- **GPU machines (optional):** Install the NVIDIA Container Toolkit so `--gpus` passthrough works inside containers, and verify `nvidia-smi` succeeds on the host.

Verify Docker before starting a worker:

```bash
docker info
```

## One-command install

Install the `janus-worker` CLI with **`uv`** or **`pipx`**:

```bash
# Using uv
uv tool install git+https://github.com/JHK0723/JanusForge.git

# Or using pipx
pipx install git+https://github.com/JHK0723/JanusForge.git
```

From a local clone of the repository:

```bash
uv tool install .
```

## One-command registration and start

Pass your team's enrolment token via `JANUS_ENROLMENT_TOKEN` (recommended so the token stays out of `ps` and shell history):

```bash
JANUS_ENROLMENT_TOKEN=<ENROLMENT_TOKEN> janus-worker --api-url https://your-api-url
```

(`--enrolment-token <ENROLMENT_TOKEN>` is also supported as a fallback.)

On first run, the worker calls `POST /v1/workers/register`, saves its `worker_id` and `worker_token` under `--workspace-dir` (default `./workspace`), and begins polling for trials. Subsequent restarts reuse the saved identity automatically.

To register and persist credentials without starting the polling loop:

```bash
JANUS_ENROLMENT_TOKEN=<ENROLMENT_TOKEN> janus-worker --api-url https://your-api-url --register-only
```

## Environment variables

All CLI flags can also be configured via environment variables (`Contract.md` section 12):

| Variable | Description | Default |
| --- | --- | --- |
| `JANUS_API_URL` | Control-plane base URL | `http://localhost:8000` |
| `JANUS_ENROLMENT_TOKEN` | Enrolment token for first-time registration | unset |
| `JANUS_WORKER_TOKEN` | Existing worker bearer token | unset |
| `JANUS_WORKSPACE_DIR` | Directory for worker identity and trial workspaces | `./workspace` |
| `JANUS_MAX_SLOTS` | Override maximum concurrent trial slots | hardware-derived |
