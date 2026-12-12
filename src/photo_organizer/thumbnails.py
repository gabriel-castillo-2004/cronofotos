"""Compatibility facade for ThumbnailCache (using ImageOps.exif_transpose) and face cluster helpers."""

from __future__ import annotations

from photo_organizer.adapters.face_clusters import (
    discover_frequent_faces,
    extract_top_face_crops,
    load_face_clusters,
    update_face_cluster,
)
from photo_organizer.adapters.thumb_cache import Image, ImageOps, ThumbnailCache

__all__ = [
    "Image",
    "ImageOps",
    "ThumbnailCache",
    "discover_frequent_faces",
    "extract_top_face_crops",
    "load_face_clusters",
    "update_face_cluster",
]
