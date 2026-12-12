"""Compatibility facade re-exporting domain clustering and offline geocoder."""

from __future__ import annotations

from photo_organizer.adapters.geocoder import offline_reverse_geocode
from photo_organizer.domain.clustering_engine import cluster_and_stage_items
from photo_organizer.domain.models import ClusterItem, haversine_km
from photo_organizer.domain.taxonomy import (
    DOCUMENT_RE,
    SCREENSHOT_RE,
    WHATSAPP_RE,
    is_screenshot_or_document,
)

__all__ = [
    "ClusterItem",
    "DOCUMENT_RE",
    "SCREENSHOT_RE",
    "WHATSAPP_RE",
    "cluster_and_stage_items",
    "haversine_km",
    "is_screenshot_or_document",
    "offline_reverse_geocode",
]
