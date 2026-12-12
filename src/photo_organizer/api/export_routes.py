"""Two-phase export, portable plan export/import, and in-place refine routes."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, HTTPException

from photo_organizer.api.schemas import (
    ExportRequest,
    PlanExportRequest,
    PlanImportRequest,
    TreeRefineRequest,
)
from photo_organizer.services.app_core import _LocalAppCore
from photo_organizer.services.smart_albums_service import ApiError


async def _run_sync(fn: Callable[..., Any], *args: Any) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(fn, *args)
    except ApiError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def register_export_routes(app: FastAPI, core: _LocalAppCore) -> None:
    """Register /api/export and /api/tree/plan/* + /api/tree/refine routes."""

    @app.get("/api/tree/plan/export")
    async def export_plan_get(job_id: str | None = None) -> dict[str, Any]:
        return await _run_sync(core.export_tree_plan, job_id)

    @app.post("/api/tree/plan/export")
    async def export_plan_post(payload: PlanExportRequest | None = None) -> dict[str, Any]:
        return await _run_sync(core.export_tree_plan, payload.job_id if payload else None)

    @app.post("/api/tree/plan/import")
    async def import_plan_post(payload: PlanImportRequest) -> dict[str, Any]:
        return await _run_sync(core.import_tree_plan, payload.job_id, payload.plan, payload.plan_path)

    @app.post("/api/tree/refine")
    async def refine_tree_post(payload: TreeRefineRequest) -> dict[str, Any]:
        return await _run_sync(
            core.refine_tree, payload.job_id, payload.dest_dir, payload.plan, payload.plan_path
        )

    @app.get("/api/export/summary")
    async def export_summary_get(job_id: str | None = None) -> dict[str, Any]:
        return await _run_sync(core.export_summary, job_id)

    @app.post("/api/export")
    async def export_tree(payload: ExportRequest) -> dict[str, Any]:
        return await _run_sync(
            core.export_tree,
            payload.job_id,
            payload.batch_size,
            payload.solo_primer_lote,
            payload.incremental_mode,
            payload.master_index_path,
            payload.only_pending,
        )
