"""docs/api/openapi.json is generated from the app and must be committed up to date."""

from __future__ import annotations

import json

from Backend.tools.export_openapi import SPEC_PATH, render_spec

WORKER_PATHS = {
    "/v1/workers/register",
    "/v1/workers/heartbeat",
    "/v1/trials/claim",
    "/v1/trials/{trial_id}/heartbeat",
    "/v1/trials/{trial_id}/upload-url",
    "/v1/trials/{trial_id}/result",
}


def test_committed_spec_is_up_to_date() -> None:
    committed = SPEC_PATH.read_text(encoding="utf-8")
    assert committed == render_spec(), (
        "docs/api/openapi.json is stale: run `uv run python -m Backend.tools.export_openapi`"
    )


def test_spec_has_every_worker_endpoint() -> None:
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    assert set(spec["paths"]) >= WORKER_PATHS
    assert all("post" in spec["paths"][p] for p in WORKER_PATHS)
    assert not any(p.startswith("/mock-storage") for p in spec["paths"])


def test_error_descriptions_do_not_depend_on_python_version() -> None:
    # http.HTTPStatus(422).phrase differs between Python 3.12 and 3.13+.
    from Backend.api.errors import error_responses

    assert error_responses(422)[422]["description"] == "Unprocessable Content"
