"""Tree query, folder mutation, recluster, and smart-album routes."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, HTTPException, Query

from photo_organizer.api.schemas import (
    FolderCreateRequest,
    FolderMergeRequest,
    FolderRenameRequest,
    FolderSplitRequest,
    ItemMoveRequest,
    SmartAlbumCreateRequest,
    SmartAlbumUpdateRequest,
    TreeCleanNamesRequest,
    TreeReclusterRequest,
    TreeSnapshotCreateRequest,
)
from photo_organizer.services.app_core import _LocalAppCore
from photo_organizer.services.smart_albums_service import ApiError


async def _run_json(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except ApiError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def _register_smart_album_routes(app: FastAPI, core: _LocalAppCore) -> None:
    @app.get("/api/smart-albums")
    async def list_smart_albums(job_id: str | None = None) -> dict[str, Any]:
        return await asyncio.to_thread(core.list_smart_albums, job_id)

    @app.post("/api/smart-albums")
    async def create_smart_album(payload: SmartAlbumCreateRequest) -> dict[str, Any]:
        return await _run_json(core.create_smart_album, payload.model_dump(exclude_none=True), payload.job_id)

    @app.put("/api/smart-albums/{album_id}")
    async def update_smart_album(album_id: str, payload: SmartAlbumUpdateRequest) -> dict[str, Any]:
        return await _run_json(
            core.update_smart_album, album_id, payload.model_dump(exclude_unset=True), payload.job_id
        )

    @app.delete("/api/smart-albums/{album_id}")
    async def delete_smart_album(album_id: str) -> dict[str, Any]:
        return await _run_json(core.delete_smart_album, album_id)


def _register_tree_mutation_routes(app: FastAPI, core: _LocalAppCore) -> None:
    @app.post("/api/tree/folders/rename")
    @app.post("/api/tree/rename")
    async def rename_folder(payload: FolderRenameRequest) -> dict[str, Any]:
        return await asyncio.to_thread(core.rename_folder, payload.job_id, payload.old_folder, payload.new_folder)

    @app.post("/api/tree/folders/merge")
    @app.post("/api/tree/merge")
    async def merge_folders(payload: FolderMergeRequest) -> dict[str, Any]:
        sources = payload.from_folders or ([payload.from_folder] if payload.from_folder else [])
        return await asyncio.to_thread(core.merge_folders, payload.job_id, sources, payload.to_folder)

    @app.post("/api/tree/split")
    async def split_folder(payload: FolderSplitRequest) -> dict[str, Any]:
        return await asyncio.to_thread(
            core.split_folder,
            payload.job_id,
            payload.folder,
            mode=payload.mode,
            gps_distance_km=payload.gps_distance_km,
        )

    @app.post("/api/tree/recluster")
    async def recluster_tree(payload: TreeReclusterRequest) -> dict[str, Any]:
        return await asyncio.to_thread(
            core.recluster_tree,
            payload.job_id,
            time_gap_hours=payload.time_gap_hours,
            gps_distance_km=payload.gps_distance_km,
            separate_captures=payload.separate_captures,
            preserve_manual=payload.preserve_manual,
        )

    @app.post("/api/tree/folders/create")
    async def create_folder(payload: FolderCreateRequest) -> dict[str, Any]:
        return await _run_json(core.create_folder, payload.job_id, payload.folder)

    @app.post("/api/tree/items/move")
    async def move_item(payload: ItemMoveRequest) -> dict[str, Any]:
        return await asyncio.to_thread(core.move_item, payload.job_id, payload.item_id, payload.to_folder)


def _register_snapshot_routes(app: FastAPI, core: _LocalAppCore) -> None:
    @app.post("/api/tree/clean-generic-names")
    async def clean_generic_names(payload: TreeCleanNamesRequest) -> dict[str, Any]:
        return await _run_json(core.clean_generic_names, payload.job_id)

    @app.get("/api/tree/snapshots")
    async def list_snapshots(job_id: str | None = None) -> dict[str, Any]:
        return await asyncio.to_thread(core.list_snapshots, job_id)

    @app.post("/api/tree/snapshots")
    async def create_snapshot(payload: TreeSnapshotCreateRequest) -> dict[str, Any]:
        return await _run_json(core.create_snapshot, payload.job_id, payload.name)

    @app.post("/api/tree/snapshots/{snapshot_id}/restore")
    async def restore_snapshot(snapshot_id: str) -> dict[str, Any]:
        return await _run_json(core.restore_snapshot, snapshot_id)


def register_tree_routes(app: FastAPI, core: _LocalAppCore) -> None:
    """Register /api/tree/* and /api/smart-albums/* routes."""

    @app.get("/api/tree")
    async def get_tree(
        job_id: str | None = None,
        folder: str | None = None,
        page: int = Query(1, ge=1),
        page_size: int = Query(50, ge=1, le=200),
        q: str | None = None,
        tags: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        orientation: str | None = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            core.get_tree, job_id, folder, page, page_size, q, tags, date_from, date_to, orientation
        )

    _register_smart_album_routes(app, core)
    _register_tree_mutation_routes(app, core)
    _register_snapshot_routes(app, core)
