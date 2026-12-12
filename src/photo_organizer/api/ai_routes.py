"""AI classification, regeneration, tree suggestions, and debate routes."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException

from photo_organizer.api.schemas import (
    AIClassifyRequest,
    AIDebateRequest,
    AIEnrichCatalogRequest,
    AIRegenerateRequest,
    AITreeApplyRequest,
    AITreeSuggestionsRequest,
)
from photo_organizer.services.app_core import _LocalAppCore
from photo_organizer.services.smart_albums_service import ApiError


def register_ai_routes(app: FastAPI, core: _LocalAppCore) -> None:
    """Register /api/ai/* and /api/tree/ai-* routes."""

    @app.post("/api/ai/classify")
    async def ai_classify(payload: AIClassifyRequest) -> dict[str, Any]:
        return await asyncio.to_thread(
            core.ai_classify,
            payload.item_ids,
            payload.confirmed,
            payload.batch_size,
            payload.solo_primer_lote,
        )

    @app.post("/api/ai/regenerate")
    async def ai_regenerate(payload: AIRegenerateRequest) -> dict[str, Any]:
        return await asyncio.to_thread(core.regenerate_ai_names, payload.job_id)

    @app.post("/api/tree/ai-suggestions")
    async def ai_tree_suggestions(payload: AITreeSuggestionsRequest) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(core.get_ai_tree_suggestions, payload.job_id)
        except ApiError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @app.post("/api/tree/apply-suggestions")
    async def ai_tree_apply(payload: AITreeApplyRequest) -> dict[str, Any]:
        return await asyncio.to_thread(core.apply_ai_tree_suggestions, payload.job_id, payload.suggestions)

    @app.post("/api/tree/ai-debate")
    async def ai_debate(payload: AIDebateRequest) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(core.run_ai_debate, payload.job_id, resume=payload.resume)
        except ApiError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @app.post("/api/ai/cancel")
    async def ai_cancel() -> dict[str, Any]:
        return core.cancel_ai()

    @app.post("/api/ai/enrich-catalog")
    async def ai_enrich_catalog(payload: AIEnrichCatalogRequest | None = None) -> dict[str, Any]:
        return await asyncio.to_thread(
            core.enrich_catalog,
            payload.job_id if payload else None,
            preserve_manual=payload.preserve_manual if payload else True,
        )
