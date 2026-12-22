"""Live WorkerService + Docker sandbox integration test (Task B9).

Skips cleanly when Docker daemon is unavailable.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from Backend.mock.worker_api import CURRENT_ATTEMPT, TRIAL_ID, WORKER_ID, WORKER_TOKEN
from Engine.backend_client import BackendClient
from Engine.config import WorkerSettings
from Engine.executor import TrialExecutionResult, execute_trial
from Engine.hardware import HardwareInfo
from Engine.worker_service import WorkerService
from sandbox import is_docker_available
from tests.unit.engine.test_worker_protocol import _mock_session

SANDBOX_IMAGE = "python:3.12-slim"


@pytest.fixture(scope="module", autouse=True)
def _require_docker() -> None:
    if not is_docker_available():
        pytest.skip("Docker daemon is not running")
    docker_bin = shutil.which("docker") or "docker"
    inspect = subprocess.run(  # noqa: S603
        [docker_bin, "image", "inspect", SANDBOX_IMAGE],
        capture_output=True,
        check=False,
    )
    if inspect.returncode != 0:
        subprocess.run([docker_bin, "pull", SANDBOX_IMAGE], check=True, timeout=120)  # noqa: S603


def test_worker_runs_trial_end_to_end_inside_real_docker_sandbox(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = WorkerSettings(
        api_url="http://mock.local",
        enrolment_token=None,
        worker_token=WORKER_TOKEN,
        workspace_dir=tmp_path / "workspace",
        max_slots=1,
    )
    client = BackendClient(settings=settings, session=_mock_session())
    client.worker_id = str(WORKER_ID)

    reports: list[dict[str, Any]] = []
    orig_report = client.report_result

    def spy_report(trial_id: str, **kwargs: Any) -> None:
        reports.append({"trial_id": trial_id, **kwargs})
        orig_report(trial_id, **kwargs)

    monkeypatch.setattr(client, "report_result", spy_report)

    script = (
        "import json, os, pathlib\n"
        "assert os.getuid() != 0\n"
        "assert 'JANUS_WORKER_TOKEN' not in os.environ\n"
        "p = json.loads(os.environ['JANUS_TRIAL_PARAMS'])\n"
        "out = pathlib.Path(os.environ['OUTPUT_DIR']) / 'metric.txt'\n"
        "out.write_text(str(p['lr']), encoding='utf-8')\n"
        "print('METRIC=0.77')\n"
    )

    def sandboxed_executor(
        assignment: Mapping[str, Any],
        workspace: Path,
        hardware: HardwareInfo,
        *,
        cancel_event: threading.Event | None = None,
        dataset_sha256: str = "",
    ) -> TrialExecutionResult:
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "train.py").write_text(script, encoding="utf-8")
        patched = {**assignment, "image": SANDBOX_IMAGE}
        return execute_trial(
            patched,
            workspace,
            hardware,
            cancel_event=cancel_event,
            dataset_sha256=dataset_sha256,
        )

    service = WorkerService(
        settings=settings,
        client=client,
        hardware={"cpu_cores": 2, "ram_gb": 4.0, "gpus": []},
        executor=sandboxed_executor,
        dataset_fetcher=lambda _ref, _ws: "ds-sha",
        heartbeat_interval_s=60.0,
    )
    assert service.run_once(claim_wait_s=0) is True

    assert len(reports) == 1
    assert reports[0]["status"] == "SUCCEEDED"
    assert reports[0]["metric"] == pytest.approx(0.77)
    assert any(a.endswith("metric.txt") for a in reports[0]["artifacts"])
    assert any(a.endswith(".stdout.log") for a in reports[0]["artifacts"])
    bundle = reports[0]["bundle"]
    assert isinstance(bundle, dict)
    assert bundle["image_digest"] != SANDBOX_IMAGE
    assert "sha256:" in bundle["image_digest"]
    assert bundle["python_version"].startswith("3.")
    assert isinstance(bundle["libraries"], dict)
    assert bundle["dataset_sha256"] == "ds-sha"
    assert not (settings.workspace_dir / f"trial_{TRIAL_ID}_attempt_{CURRENT_ATTEMPT}").exists()
