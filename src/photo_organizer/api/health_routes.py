"""Static asset, health, settings, and OS folder routes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse

from photo_organizer.api.schemas import (
    CustomPlaceCreateRequest,
    FolderBrowseRequest,
    OpenDestinationRequest,
    SettingsUpdateRequest,
)
from photo_organizer.services.app_core import _LocalAppCore
from photo_organizer.services.smart_albums_service import ApiError

_FALLBACK_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="14" fill="#0f172a"/>'
    '<text x="50%" y="54%" dominant-baseline="middle" text-anchor="middle" font-size="34">📷</text>'
    "</svg>"
)


def _register_static_routes(app: FastAPI, static_dir: Path) -> None:
    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(static_dir / "index.html")

    @app.get("/favicon.svg")
    async def favicon() -> Response:
        svg_path = static_dir / "favicon.svg"
        if svg_path.is_file():
            return FileResponse(svg_path, media_type="image/svg+xml")
        return Response(content=_FALLBACK_SVG, media_type="image/svg+xml")

    @app.get("/styles.css")
    async def styles_css() -> FileResponse:
        return FileResponse(static_dir / "styles.css", media_type="text/css")

    @app.get("/app.js")
    async def app_js() -> FileResponse:
        return FileResponse(static_dir / "app.js", media_type="application/javascript")


def _register_system_routes(app: FastAPI, core: _LocalAppCore) -> None:
    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return await asyncio.to_thread(core.health)

    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        return core.get_settings()

    @app.post("/api/settings")
    async def update_settings(payload: SettingsUpdateRequest) -> dict[str, Any]:
        return await asyncio.to_thread(core.update_settings, payload.model_dump())

    @app.post("/api/system/browse-folder")
    async def browse_folder(payload: FolderBrowseRequest | None = None) -> dict[str, Any]:
        return await asyncio.to_thread(core.browse_folder, payload.initial_dir if payload else None)

    @app.post("/api/open-destination")
    async def open_destination(payload: OpenDestinationRequest) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(core.open_destination, payload.job_id, payload.path)
        except ApiError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @app.post("/api/system/open-folder")
    async def open_system_folder(payload: OpenDestinationRequest) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(core.open_system_folder, payload.job_id, payload.path)
        except ApiError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def _register_places_routes(app: FastAPI, core: _LocalAppCore) -> None:
    @app.get("/api/settings/places")
    async def list_places() -> dict[str, Any]:
        return await asyncio.to_thread(core.list_places)

    @app.post("/api/settings/places")
    async def add_place(payload: CustomPlaceCreateRequest) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                core.add_place, payload.name, payload.lat, payload.lon, payload.radius_km
            )
        except ApiError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @app.delete("/api/settings/places/{place_id}")
    async def delete_place(place_id: str) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(core.delete_place, place_id)
        except ApiError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def register_health_routes(app: FastAPI, core: _LocalAppCore, static_dir: Path) -> None:
    """Register static SPA assets, /api/health, /api/settings, and OS folder routes."""
    _register_static_routes(app, static_dir)
    _register_system_routes(app, core)
    _register_places_routes(app, core)
