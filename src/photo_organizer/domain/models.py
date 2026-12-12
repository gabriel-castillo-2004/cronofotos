"""Pure domain models and date/distance utilities."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime


@dataclass
class ClusterItem:
    """Single media item prepared for temporal/spatial clustering."""

    id: str
    source_path: str
    ext: str
    sha256: str
    is_duplicate: bool
    captured_at: str | None
    latitude: float | None
    longitude: float | None
    route_reason: str | None = None
    ai_label: str | None = None
    has_camera_exif: bool = False
    file_size: int | None = None
    duration_sec: float | None = None


def parse_iso_dt(iso_str: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string safely."""
    if not iso_str:
        return None
    try:
        return datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    except ValueError:
        return None


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometers between two WGS84 coordinates."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))
