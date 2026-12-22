"""JanusForge control plane API (Contract.md sections 6 and 7).

Run it with ``uvicorn Backend.main:app``. It needs ``DATABASE_URL`` (Contract.md
section 12) pointing at a Postgres with every migration in supabase/migrations
applied. Workers never get that URL: they only hold a worker token.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, Query, Request, Response

from Backend.api.app_info import API_DESCRIPTION, API_TITLE, API_VERSION
from Backend.api.errors import ApiError, install_error_handlers
from Backend.api.request_id import RequestIdMiddleware
from Backend.api.study_api import studies
from Backend.api.worker_api import (
    LEASE_SECONDS,
    WorkerApiState,
    make_pool,
    trials,
    workers,
)
from Backend.events.reaper import REAP_INTERVAL_SECONDS, run_reaper
from Backend.storage import ArtifactStore, DevArtifactStore, UploadRejectedError


def _install_dev_storage(app: FastAPI, store: DevArtifactStore) -> None:
    """PUT target of DevArtifactStore URLs. Hidden from the spec: A17 replaces it."""

    @app.put(store.route_prefix + "/{path:path}", status_code=200, include_in_schema=False)
    async def dev_storage_put(
        path: str,
        request: Request,
        expires: Annotated[int, Query()],
        size: Annotated[int, Query(ge=1)],
        sig: Annotated[str, Query(pattern=r"^[0-9a-f]{64}$")],
    ) -> Response:
        try:
            target = store.check_upload(path, expires, size, sig)
        except UploadRejectedError as exc:
            raise ApiError(exc.status_code, "unauthorized", exc.message) from exc
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > size:
                raise ApiError(413, "validation_error", "upload is larger than its signed size")
        if len(data) != size:
            raise ApiError(422, "validation_error", "upload size does not match its signed size")
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".partial")
        partial.write_bytes(bytes(data))
        partial.replace(target)
        return Response(status_code=200)


def create_app(
    database_url: str | None = None,
    *,
    store: ArtifactStore | None = None,
    lease_seconds: int = LEASE_SECONDS,
    claim_poll_seconds: float = 1.0,
    jwt_secret: str | None = None,
    events_mode: str | None = None,
    reaper_interval_seconds: float | None = REAP_INTERVAL_SECONDS,
) -> FastAPI:
    artifact_store = store if store is not None else DevArtifactStore()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        url = database_url or os.environ.get("DATABASE_URL")
        if not url:
            raise RuntimeError("DATABASE_URL is not set")
        mode = events_mode or os.environ.get("EVENTS_MODE", "inline")
        if mode not in ("inline", "rabbitmq"):
            raise RuntimeError(f"EVENTS_MODE must be inline or rabbitmq, got {mode!r}")
        pool = make_pool(url)
        pool.open()
        app.state.worker_api = WorkerApiState(
            pool=pool,
            store=artifact_store,
            lease_seconds=lease_seconds,
            claim_poll_seconds=claim_poll_seconds,
            events_inline=mode == "inline",
        )
        app.state.jwt_secret = jwt_secret or os.environ.get("SUPABASE_JWT_SECRET")
        # Inline mode: reap expired leases (A9) and dispatch pending events (A11) on a
        # timer. With rabbitmq the consumers service does both. None turns it off.
        reaper = (
            asyncio.create_task(
                run_reaper(pool, interval_s=reaper_interval_seconds, inline_events=True)
            )
            if reaper_interval_seconds and mode == "inline"
            else None
        )
        try:
            yield
        finally:
            if reaper is not None:
                reaper.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await reaper
            pool.close()

    app = FastAPI(
        title=API_TITLE,
        version=API_VERSION,
        description=API_DESCRIPTION,
        lifespan=lifespan,
    )
    app.add_middleware(RequestIdMiddleware)
    install_error_handlers(app)
    app.include_router(workers)
    app.include_router(trials)
    app.include_router(studies)
    if isinstance(artifact_store, DevArtifactStore):
        _install_dev_storage(app, artifact_store)
    return app


app = create_app()
