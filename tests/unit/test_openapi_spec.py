"""docs/api/openapi.json is generated from the app and must be committed up to date."""

from __future__ import annotations

import json

from Backend.main import create_app
from Backend.mock.worker_api import create_app as create_mock_app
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


def test_mock_matches_the_real_worker_api() -> None:
    """The worker is built against the mock: it must stay a faithful stand-in.

    The mock covers only the worker API, so compare those paths and every schema
    they use; the researcher API (studies) exists only in the real app.
    """
    real, mock = create_app().openapi(), create_mock_app().openapi()
    assert set(mock["paths"]) == WORKER_PATHS
    for path in WORKER_PATHS:
        assert real["paths"][path] == mock["paths"][path], path
    for name, schema in mock["components"]["schemas"].items():
        assert real["components"]["schemas"][name] == schema, name
    assert (
        real["components"]["securitySchemes"]["HTTPBearer"]
        == (mock["components"]["securitySchemes"]["HTTPBearer"])
    )


def test_spec_has_the_study_endpoints() -> None:
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    assert {"post", "get"} <= set(spec["paths"]["/v1/studies"])
    assert "get" in spec["paths"]["/v1/studies/{study_id}"]
    assert "SupabaseJWT" in spec["components"]["securitySchemes"]


def test_dev_storage_is_not_in_the_spec() -> None:
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    assert not any(p.startswith("/v1/dev-storage") for p in spec["paths"])
