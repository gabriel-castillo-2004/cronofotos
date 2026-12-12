"""Compatibility facade re-exporting library index and PipelineOrchestrator."""

from __future__ import annotations

from photo_organizer.config import is_onedrive_placeholder
from photo_organizer.services.ingest_service import PipelineOrchestrator, ProgressSnapshot
from photo_organizer.services.library_index import (
    DEFAULT_BATCH_SIZE,
    INDEX_FILENAME,
    MASTER_INDEX_FILENAME,
    MASTER_PLAN_FILENAME,
    PORTABLE_PLAN_FILENAME,
    VALID_BATCH_SIZES,
    compute_sha256_streaming,
    load_index_file,
    load_index_or_plan_file,
    load_library_index,
    load_master_index,
    load_plan_as_index,
    normalize_batch_size,
    save_index_file,
    save_library_index,
)

__all__ = [
    "DEFAULT_BATCH_SIZE",
    "INDEX_FILENAME",
    "MASTER_INDEX_FILENAME",
    "MASTER_PLAN_FILENAME",
    "PORTABLE_PLAN_FILENAME",
    "PipelineOrchestrator",
    "is_onedrive_placeholder",
    "ProgressSnapshot",
    "VALID_BATCH_SIZES",
    "compute_sha256_streaming",
    "load_index_file",
    "load_index_or_plan_file",
    "load_library_index",
    "load_master_index",
    "load_plan_as_index",
    "normalize_batch_size",
    "save_index_file",
    "save_library_index",
]
