"""Thumbnails, reference people, and face cluster routes."""

from __future__ import annotations

import asyncio
import mimetypes
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse

from photo_organizer.api.multipart import parse_multipart_form as _parse_multipart_form
from photo_organizer.api.schemas import (
    BatchClassifyRequest,
    CurateApplyRequest,
    CurateDecisionRequest,
    CurateUndoRequest,
    FaceClusterUpdateRequest,
    FaceDiscoverRequest,
    QuarantineRestoreRequest,
)
from photo_organizer.services.app_core import _LocalAppCore
from photo_organizer.services.curate_service import (
    apply_swipe_curation,
    empty_quarantine,
    get_curate_queue,
    list_quarantined_items,
    record_curate_decision,
    resolve_media_file_path,
    restore_quarantined_items,
    undo_last_curation,
)
from photo_organizer.services.smart_albums_service import ApiError


async def _run_json(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except ApiError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


async def _run_image(fn: Callable[..., tuple[bytes, str]], arg: str) -> Response:
    try:
        data, ctype = await asyncio.to_thread(fn, arg)
        return Response(content=data, media_type=ctype)
    except ApiError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def _register_people_routes(app: FastAPI, core: _LocalAppCore) -> None:
    @app.get("/api/people")
    async def list_people() -> dict[str, Any]:
        return await asyncio.to_thread(core.list_people)

    @app.post("/api/people")
    async def add_person(request: Request) -> dict[str, Any]:
        try:
            body = await request.body()
            fields, files = _parse_multipart_form(request.headers.get("content-type", ""), body)
            file_tuple = files.get("file") or files.get("image") or next(iter(files.values()), None)
            if file_tuple is None:
                raise ApiError(400, "Falta el archivo de imagen")
            return await asyncio.to_thread(core.add_person, fields.get("label", ""), file_tuple[0], file_tuple[1])
        except ApiError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @app.delete("/api/people/{person_id}")
    async def delete_person(person_id: str) -> dict[str, Any]:
        return await _run_json(core.delete_person, person_id)

    @app.get("/api/people/{person_id}/image")
    async def get_person_image(person_id: str) -> Response:
        return await _run_image(core.get_person_image, person_id)


def _register_face_routes(app: FastAPI, core: _LocalAppCore) -> None:
    @app.post("/api/faces/discover")
    async def discover_faces(payload: FaceDiscoverRequest | None = None) -> dict[str, Any]:
        return await _run_json(core.start_face_discovery, payload.job_id if payload else None)

    @app.get("/api/faces/discover/status")
    async def face_discover_status() -> dict[str, Any]:
        return core.get_face_discovery_status()

    @app.get("/api/faces/clusters")
    async def list_face_clusters(include_ignored: bool = False) -> dict[str, Any]:
        return await asyncio.to_thread(core.list_face_clusters, include_ignored=include_ignored)

    @app.get("/api/faces/clusters/{cluster_id}/image")
    async def get_face_cluster_image(cluster_id: str) -> Response:
        return await _run_image(core.get_face_cluster_image, cluster_id)

    @app.patch("/api/faces/clusters/{cluster_id}")
    async def update_face_cluster_route(cluster_id: str, payload: FaceClusterUpdateRequest) -> dict[str, Any]:
        return await _run_json(
            core.update_face_cluster_entry,
            cluster_id,
            label=payload.label,
            ignored=payload.ignored,
        )


def _register_curate_routes(app: FastAPI, core: _LocalAppCore) -> None:
    @app.get("/api/curate/queue")
    async def curate_queue_route(
        folder: str | None = None,
        job_id: str | None = None,
        page: int = 1,
        page_size: int = 200,
        include_kept: bool = False,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            get_curate_queue,
            core.cfg.db_path,
            core.cfg,
            folder=folder,
            job_id=job_id,
            page=page,
            page_size=page_size,
            include_kept=include_kept,
        )

    @app.post("/api/curate/decision")
    async def curate_decision_route(payload: CurateDecisionRequest) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                record_curate_decision,
                core.cfg.db_path,
                str(payload.item_id),
                payload.decision,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/curate/undo")
    async def curate_undo_route(payload: CurateUndoRequest | None = None) -> dict[str, Any]:
        return await asyncio.to_thread(
            undo_last_curation,
            core.cfg.db_path,
            core.cfg,
            folder=payload.folder if payload else None,
            job_id=payload.job_id if payload else None,
        )

    @app.post("/api/curate/apply")
    async def curate_apply_route(payload: CurateApplyRequest) -> dict[str, Any]:
        ids = [str(i) for i in (payload.quarantine_ids or payload.discard_ids)]
        return await asyncio.to_thread(
            apply_swipe_curation,
            core.cfg.db_path,
            core.cfg,
            ids,
            payload.job_id,
        )

    @app.get("/api/curate/quarantine")
    async def list_quarantine_route(job_id: str | None = None) -> dict[str, Any]:
        return await asyncio.to_thread(list_quarantined_items, core.cfg.db_path, job_id)

    @app.post("/api/curate/quarantine/restore")
    async def restore_quarantine_route(payload: QuarantineRestoreRequest) -> dict[str, Any]:
        return await asyncio.to_thread(
            restore_quarantined_items,
            core.cfg.db_path,
            core.cfg,
            [str(i) for i in payload.item_ids],
            payload.job_id,
        )

    @app.delete("/api/curate/quarantine")
    async def empty_quarantine_route(job_id: str | None = None) -> dict[str, Any]:
        return await asyncio.to_thread(empty_quarantine, core.cfg.db_path, core.cfg, job_id)


def register_media_routes(app: FastAPI, core: _LocalAppCore) -> None:
    """Register /api/thumbnails/*, /api/people/*, and /api/faces/* routes."""

    @app.get("/api/thumbnails/{item_id}")
    async def get_thumbnail(item_id: str) -> Response:
        try:
            data = await asyncio.to_thread(core.get_thumbnail, item_id)
            return Response(content=data, media_type="image/jpeg")
        except ApiError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @app.post("/api/media/batch-classify")
    async def batch_classify_route(payload: BatchClassifyRequest) -> dict[str, Any]:
        return await _run_json(
            core.batch_classify,
            payload.job_id,
            [it.model_dump() for it in payload.items],
        )

    @app.get("/api/media/{item_id}/file")
    async def get_media_file(item_id: str) -> FileResponse:
        path = await asyncio.to_thread(resolve_media_file_path, core.cfg.db_path, core.cfg, item_id)
        if path is None or not path.is_file():
            raise HTTPException(status_code=404, detail="Archivo multimedia no encontrado")
        guessed, _ = mimetypes.guess_type(str(path))
        return FileResponse(path, media_type=guessed or "application/octet-stream")

    _register_people_routes(app, core)
    _register_face_routes(app, core)
    _register_curate_routes(app, core)
