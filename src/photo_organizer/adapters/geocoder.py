"""Offline reverse geocoding adapter with priority custom GPS places."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from photo_organizer.domain.models import haversine_km

try:
    import reverse_geocoder as _rg  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    _rg = None

_DEFAULT_DB_PATH: Path | None = None

_KNOWN_CITIES: tuple[tuple[float, float, str], ...] = (
    (19.4326, -99.1332, "Ciudad de México, MX"),
    (17.0732, -96.7266, "Oaxaca, MX"),
    (20.6597, -103.3496, "Guadalajara, MX"),
    (25.6866, -100.3161, "Monterrey, MX"),
    (21.1619, -86.8515, "Cancún, MX"),
    (19.0414, -98.2063, "Puebla, MX"),
    (20.9674, -89.5926, "Mérida, MX"),
    (40.4168, -3.7038, "Madrid, ES"),
    (41.3874, 2.1686, "Barcelona, ES"),
    (40.7128, -74.0060, "New York, US"),
    (48.8566, 2.3522, "Paris, FR"),
    (51.5072, -0.1276, "London, GB"),
    (35.6762, 139.6503, "Tokyo, JP"),
)


def set_default_db_path(db_path: Path | None) -> None:
    """Register default SQLite db_path for custom GPS place lookups."""
    global _DEFAULT_DB_PATH
    _DEFAULT_DB_PATH = db_path


def load_custom_places(db_path: Path | None = None) -> list[dict[str, Any]]:
    """Read user-defined custom_places from SQLite without raising if absent."""
    target = db_path or _DEFAULT_DB_PATH
    if target is None or not target.is_file():
        return []
    try:
        conn = sqlite3.connect(target, timeout=2.0)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT id, name, lat, lon, radius_km FROM custom_places ORDER BY name ASC").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
    except sqlite3.Error:
        return []


def match_custom_place(
    lat: float,
    lon: float,
    places: list[dict[str, Any]],
) -> str | None:
    """Return the closest custom place name within its configured radius_km."""
    best_name: str | None = None
    best_dist = float("inf")
    for place in places:
        radius = float(place.get("radius_km") or 1.0)
        dist = haversine_km(lat, lon, float(place["lat"]), float(place["lon"]))
        if dist <= radius and dist < best_dist:
            best_dist = dist
            best_name = str(place["name"]).strip() or None
    return best_name


def _rg_lookup(lat: float, lon: float) -> str | None:
    if _rg is None:
        return None
    try:
        matches = _rg.search((lat, lon), mode=1)
        if matches:
            label = f"{matches[0].get('name', '')}, {matches[0].get('cc', '')}".strip(", ")
            return label or None
    except Exception:
        return None
    return None


def offline_reverse_geocode(
    lat: float | None,
    lon: float | None,
    *,
    db_path: Path | None = None,
    custom_places: list[dict[str, Any]] | None = None,
) -> str | None:
    """Resolve custom GPS places first by Haversine, then offline city fallback."""
    if lat is None or lon is None:
        return None
    places = custom_places if custom_places is not None else load_custom_places(db_path)
    if custom_hit := match_custom_place(lat, lon, places):
        return custom_hit
    if rg_hit := _rg_lookup(lat, lon):
        return rg_hit
    best_city: str | None = None
    best_dist = 60.0
    for c_lat, c_lon, c_name in _KNOWN_CITIES:
        dist = haversine_km(lat, lon, c_lat, c_lon)
        if dist < best_dist:
            best_dist = dist
            best_city = c_name
    return best_city if best_city is not None else f"GPS {lat:.2f},{lon:.2f}"
