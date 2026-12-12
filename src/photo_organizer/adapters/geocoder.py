"""Offline reverse geocoding adapter."""

from __future__ import annotations

from photo_organizer.domain.models import haversine_km

try:
    import reverse_geocoder as _rg  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    _rg = None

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


def offline_reverse_geocode(lat: float | None, lon: float | None) -> str | None:
    """Resolve city/region offline via reverse_geocoder or built-in city fallback."""
    if lat is None or lon is None:
        return None
    rg_hit = _rg_lookup(lat, lon)
    if rg_hit:
        return rg_hit
    best_city: str | None = None
    best_dist = 60.0
    for c_lat, c_lon, c_name in _KNOWN_CITIES:
        dist = haversine_km(lat, lon, c_lat, c_lon)
        if dist < best_dist:
            best_dist = dist
            best_city = c_name
    return best_city if best_city is not None else f"GPS {lat:.2f},{lon:.2f}"
