"""Pydantic request schemas for the Photo Organizer FastAPI application."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ScanStartRequest(BaseModel):
    source_dir: str
    dest_dir: str
    time_gap_hours: float = 4.0
    gps_distance_km: float = 25.0
    batch_size: int = 100
    solo_primer_lote: bool = False
    incremental_mode: bool = False
    incremental: bool = False
    master_index_path: str | None = None
    previous_index_path: str | None = None


class SettingsUpdateRequest(BaseModel):
    exiftool_path: str | None = None
    ffmpeg_path: str | None = None
    antigravity_cli: str | None = None
    model: str | None = None
    gemini_model: str | None = None


class FolderBrowseRequest(BaseModel):
    initial_dir: str | None = None


class FolderRenameRequest(BaseModel):
    job_id: str
    old_folder: str
    new_folder: str


class FolderMergeRequest(BaseModel):
    job_id: str
    from_folder: str | None = None
    from_folders: list[str] | None = None
    to_folder: str


class FolderSplitRequest(BaseModel):
    job_id: str
    folder: str
    mode: str = "day"
    gps_distance_km: float = 10.0


class TreeReclusterRequest(BaseModel):
    job_id: str
    time_gap_hours: float = 24.0
    gps_distance_km: float = 25.0
    separate_captures: bool = True
    preserve_manual: bool = True


class FolderCreateRequest(BaseModel):
    job_id: str
    folder: str


class ItemMoveRequest(BaseModel):
    job_id: str
    item_id: str
    to_folder: str


class SmartAlbumCreateRequest(BaseModel):
    name: str
    icon: str = "📁"
    filters: dict[str, Any] | None = None
    filters_json: str | None = None
    job_id: str | None = None


class SmartAlbumUpdateRequest(BaseModel):
    name: str | None = None
    icon: str | None = None
    filters: dict[str, Any] | None = None
    filters_json: str | None = None
    job_id: str | None = None


class AIClassifyRequest(BaseModel):
    item_ids: list[str] = Field(default_factory=list)
    confirmed: bool = False
    batch_size: int = 100
    solo_primer_lote: bool = False


class AIRegenerateRequest(BaseModel):
    job_id: str


class AITreeSuggestionsRequest(BaseModel):
    job_id: str | None = None


class AITreeApplyRequest(BaseModel):
    job_id: str
    suggestions: list[dict[str, Any]] = Field(default_factory=list)


class PlanExportRequest(BaseModel):
    job_id: str | None = None


class PlanImportRequest(BaseModel):
    job_id: str | None = None
    plan: dict[str, Any] | None = None
    plan_path: str | None = None


class TreeRefineRequest(BaseModel):
    job_id: str | None = None
    dest_dir: str | None = None
    plan: dict[str, Any] | None = None
    plan_path: str | None = None


class AIDebateRequest(BaseModel):
    job_id: str | None = None
    resume: bool = False


class ExportRequest(BaseModel):
    job_id: str
    batch_size: int = 100
    solo_primer_lote: bool = False
    incremental_mode: bool | None = None
    only_pending: bool = True
    master_index_path: str | None = None


class OpenDestinationRequest(BaseModel):
    job_id: str | None = None
    path: str | None = None


class FaceDiscoverRequest(BaseModel):
    job_id: str | None = None


class FaceClusterUpdateRequest(BaseModel):
    label: str | None = None
    ignored: bool | None = None


class CustomPlaceCreateRequest(BaseModel):
    name: str
    lat: float
    lon: float
    radius_km: float = 1.0


class BatchClassifyItem(BaseModel):
    item_id: str
    action: str
    year_month: str | None = None
    target_folder: str | None = None


class BatchClassifyRequest(BaseModel):
    job_id: str
    items: list[BatchClassifyItem]


class TreeCleanNamesRequest(BaseModel):
    job_id: str


class TreeSnapshotCreateRequest(BaseModel):
    job_id: str
    name: str


class AIEnrichCatalogRequest(BaseModel):
    job_id: str | None = None
    preserve_manual: bool = True


class CurateApplyRequest(BaseModel):
    discard_ids: list[str] = Field(default_factory=list)
    quarantine_ids: list[str | int] = Field(default_factory=list)
    job_id: str | None = None


class CurateDecisionRequest(BaseModel):
    item_id: str | int
    decision: str


class CurateUndoRequest(BaseModel):
    folder: str | None = None
    job_id: str | None = None


class QuarantineRestoreRequest(BaseModel):
    item_ids: list[str | int] = Field(default_factory=list)
    job_id: str | None = None
