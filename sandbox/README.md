# JanusForge Sandbox

`sandbox/` executes untrusted trial code inside hardened Docker containers.

## Security Controls Applied
Every trial container runs with:
- `--network none` (no inbound or outbound network access)
- `--cap-drop ALL` and `--security-opt no-new-privileges:true`
- `--read-only` root filesystem; only the trial's `/workspace` bind mount and a 256 MB `noexec,nosuid` tmpfs at `/tmp` are writable, and `HOME=/workspace`
- A non-root user: the host's own uid:gid on Linux and macOS (so the bind mount is readable), `65534:65534` (`nobody`) on Windows or if the worker runs as root
- `--cpus`, `--memory` + `--memory-swap` (no swap), `--pids-limit`, and hard timeout (`docker rm -f`)
- Allow-listed environment variables only (the worker's environment and tokens are never passed)
- Output is streamed to a log outside the bind mount, capped at 10 MiB; artifacts are collected only from regular, single-link files in `outputs/` (symlinks are skipped)
- Curated runtime images only (`sandbox/images.py`)
- Per-slot GPU passthrough (`--gpus device=N`) when assigned

## Host Setup

### Linux (Recommended: Rootless Docker)
```bash
# Install Docker Engine and rootless extras, then run as your normal user:
dockerd-rootless-setuptool.sh install
systemctl --user enable --now docker
export DOCKER_HOST="unix://${XDG_RUNTIME_DIR}/docker.sock"
```

### Windows / macOS
Install **Docker Desktop**, start it so the Docker daemon is running, and verify:
```powershell
docker info --format "{{.ServerVersion}}"
```
