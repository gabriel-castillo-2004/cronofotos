"""Scan job lifecycle and SSE progress event routes."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse

from photo_organizer.api.schemas import ScanStartRequest
from photo_organizer.services.app_core import _LocalAppCore
from photo_organizer.services.ingest_service import ProgressSnapshot
from photo_organizer.services.smart_albums_service import ApiError


def _register_sse_route(
    app: FastAPI,
    core: _LocalAppCore,
    sse_subscribers: set[asyncio.Queue[str]],
) -> None:
    @app.get("/api/events")
    async def sse_events(request: Request) -> StreamingResponse:
        q: asyncio.Queue[str] = asyncio.Queue()
        sse_subscribers.add(q)

        async def _gen():
            try:
                yield f"data: {json.dumps(core.scan_status())}\n\n"
                while not await request.is_disconnected():
                    try:
                        yield await asyncio.wait_for(q.get(), timeout=15.0)
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                sse_subscribers.discard(q)

        return StreamingResponse(_gen(), media_type="text/event-stream")


def register_jobs_routes(
    app: FastAPI,
    core: _LocalAppCore,
    sse_subscribers: set[asyncio.Queue[str]],
) -> None:
    """Register /api/scan/* and /api/events SSE stream routes."""

    @app.post("/api/scan/start")
    async def scan_start(payload: ScanStartRequest) -> dict[str, Any]:
        try:
            loop = asyncio.get_running_loop()

            def _on_prog(snap: ProgressSnapshot) -> None:
                data = f"data: {json.dumps(snap.to_dict())}\n\n"
                for q in list(sse_subscribers):
                    loop.call_soon_threadsafe(q.put_nowait, data)

            core.orchestrator.on_progress = _on_prog
            return core.scan_start(payload.model_dump(), loop=loop)
        except ApiError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @app.post("/api/scan/pause")
    async def scan_pause() -> dict[str, Any]:
        return core.scan_pause()

    @app.post("/api/scan/resume")
    async def scan_resume() -> dict[str, Any]:
        return core.scan_resume()

    @app.get("/api/scan/status")
    async def scan_status() -> dict[str, Any]:
        return core.scan_status()

    _register_sse_route(app, core, sse_subscribers)
