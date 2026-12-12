"""Compatibility facade re-exporting ExifTool, FFmpeg, and MediaMetadataService."""

from __future__ import annotations

from photo_organizer.adapters.exiftool_adapter import (
    BinaryHealthCheck,
    BinaryHealthStatus,
    ExifToolProcess,
    extract_date_from_filename,
)
from photo_organizer.adapters.media_probe import MediaMetadataService

__all__ = [
    "BinaryHealthCheck",
    "BinaryHealthStatus",
    "ExifToolProcess",
    "MediaMetadataService",
    "extract_date_from_filename",
]
