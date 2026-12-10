"""Live Docker container escape-attempt tests (Task B8).

Requires a running Docker daemon (Docker Desktop on Windows/macOS, or rootless
Docker Engine on Linux). Skips cleanly when Docker is unavailable.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from sandbox import RunSpec, is_docker_available, run_in_sandbox

SANDBOX_TEST_IMAGE = "python:3.12-slim"


@pytest.fixture(scope="module", autouse=True)
def _require_docker() -> None:
    if not is_docker_available():
        pytest.skip("Docker daemon is not running")
    docker_bin = shutil.which("docker") or "docker"
    inspect = subprocess.run(  # noqa: S603
        [docker_bin, "image", "inspect", SANDBOX_TEST_IMAGE],
        capture_output=True,
        check=False,
    )
    if inspect.returncode != 0:
        subprocess.run(  # noqa: S603
            [docker_bin, "pull", SANDBOX_TEST_IMAGE],
            check=True,
            timeout=120,
        )


def _run_script(
    workdir: Path,
    script: str,
    *,
    memory_gb: float = 0.25,
    pids: int = 32,
    timeout_s: int = 15,
    env: dict[str, str] | None = None,
) -> tuple[dict[str, object], str]:
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "train.py").write_text(script, encoding="utf-8")
    spec: RunSpec = {
        "image": SANDBOX_TEST_IMAGE,
        "workdir": str(workdir),
        "command": ["python", "train.py"],
        "env": env or {"JANUS_TRIAL_PARAMS": '{"lr": 0.01}'},
        "limits": {
            "cpus": 1.0,
            "memory_gb": memory_gb,
            "pids": pids,
            "timeout_s": timeout_s,
        },
        "gpu_index": None,
    }
    res = run_in_sandbox(spec)
    log_text = Path(res["stdout_path"]).read_text(encoding="utf-8")
    return dict(res), log_text


def test_sandbox_happy_path_non_root_and_artifacts(tmp_path: Path) -> None:
    workdir = tmp_path / "trial"
    script = (
        "import os, pathlib\n"
        "assert os.getuid() != 0\n"
        "assert os.environ['JANUS_TRIAL_PARAMS'] == '{\"lr\": 0.01}'\n"
        "out = pathlib.Path('/workspace/outputs')\n"
        "out.mkdir(exist_ok=True)\n"
        "(out / 'result.txt').write_text('ok', encoding='utf-8')\n"
        "print('METRIC=0.875')\n"
    )
    res, log = _run_script(workdir, script)
    assert res["exit_code"] == 0, log
    assert res["timed_out"] is False
    assert res["metric"] == pytest.approx(0.875)
    assert any(p.endswith("result.txt") for p in res["artifacts"])  # type: ignore[attr-defined]


def test_sandbox_drains_chatty_output_without_deadlock(tmp_path: Path) -> None:
    workdir = tmp_path / "trial"
    script = "for i in range(15000):\n    print('step', i, 'x' * 80)\nprint('METRIC=0.95')\n"
    res, log = _run_script(workdir, script, timeout_s=15)
    assert res["exit_code"] == 0, log
    assert res["timed_out"] is False
    assert res["metric"] == pytest.approx(0.95)


def test_escape_cannot_read_worker_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JANUS_WORKER_TOKEN", "secret-worker-token")
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "secret-service-key")
    script = (
        "import os\n"
        "assert 'JANUS_WORKER_TOKEN' not in os.environ\n"
        "assert 'SUPABASE_SERVICE_KEY' not in os.environ\n"
        "print('METRIC=1.0')\n"
    )
    res, log = _run_script(tmp_path / "trial", script)
    assert res["exit_code"] == 0, log


def test_escape_cannot_open_network_socket(tmp_path: Path) -> None:
    script = (
        "import socket\n"
        "s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
        "s.settimeout(2)\n"
        "try:\n"
        "    s.connect(('1.1.1.1', 80))\n"
        "except OSError:\n"
        "    print('NETWORK_BLOCKED')\n"
        "else:\n"
        "    raise AssertionError('Outbound network connection succeeded')\n"
    )
    res, log = _run_script(tmp_path / "trial", script)
    assert res["exit_code"] == 0, log
    assert "NETWORK_BLOCKED" in log


def test_escape_cannot_write_outside_workspace(tmp_path: Path) -> None:
    script = (
        "for target in ('/etc/janus_escape', '/var/tmp/janus_escape'):\n"
        "    try:\n"
        "        with open(target, 'w', encoding='utf-8') as f:\n"
        "            f.write('pwned')\n"
        "    except OSError:\n"
        "        continue\n"
        "    raise AssertionError(f'Wrote outside workspace: {target}')\n"
        "print('METRIC=1.0')\n"
    )
    res, log = _run_script(tmp_path / "trial", script)
    assert res["exit_code"] == 0, log


def test_escape_symlinks_cannot_read_or_overwrite_host_files(tmp_path: Path) -> None:
    host_target = tmp_path / "host_target.txt"
    host_target.write_text("ORIGINAL", encoding="utf-8")
    workdir = tmp_path / "trial"

    script = (
        "import os, pathlib\n"
        "out = pathlib.Path('/workspace/outputs')\n"
        "out.mkdir(exist_ok=True)\n"
        "os.symlink('/etc/passwd', out / 'leak.txt')\n"
        "os.symlink('../host_target.txt', out / 'train.log')\n"
        "(out / 'good.txt').write_text('clean', encoding='utf-8')\n"
        "print('METRIC=1.0')\n"
    )
    res, log = _run_script(workdir, script)
    assert res["exit_code"] == 0, log
    assert host_target.read_text(encoding="utf-8") == "ORIGINAL"
    assert Path(str(res["stdout_path"])).parent != workdir
    artifacts = [Path(p).name for p in res["artifacts"]]  # type: ignore[attr-defined]
    assert artifacts == ["good.txt"]


def test_escape_fork_bomb_hits_pids_limit(tmp_path: Path) -> None:
    script = (
        "import os, time\n"
        "children = []\n"
        "try:\n"
        "    for _ in range(100):\n"
        "        pid = os.fork()\n"
        "        if pid == 0:\n"
        "            time.sleep(5)\n"
        "            os._exit(0)\n"
        "        children.append(pid)\n"
        "except OSError:\n"
        "    print('PIDS_LIMITED')\n"
        "else:\n"
        "    raise AssertionError('Fork bomb was not stopped by pids limit')\n"
    )
    res, log = _run_script(tmp_path / "trial", script, pids=12, timeout_s=10)
    assert res["exit_code"] == 0, log
    assert "PIDS_LIMITED" in log


def test_escape_exceed_memory_is_killed(tmp_path: Path) -> None:
    script = (
        "print('ALLOCATING', flush=True)\nbuf = bytearray(256 * 1024 * 1024)\nprint(len(buf))\n"
    )
    res, log = _run_script(tmp_path / "trial", script, memory_gb=0.064, timeout_s=15)
    assert res["exit_code"] != 0
    assert "ALLOCATING" in log


def test_sandbox_enforces_hard_timeout(tmp_path: Path) -> None:
    script = "import time\ntime.sleep(30)\n"
    res, _ = _run_script(tmp_path / "trial", script, timeout_s=2)
    assert res["timed_out"] is True
