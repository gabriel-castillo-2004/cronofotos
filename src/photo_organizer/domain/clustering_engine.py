"""Pure temporal/spatial clustering engine for 01_Recuerdos."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from photo_organizer.domain.models import ClusterItem, haversine_km, parse_iso_dt
from photo_organizer.domain.taxonomy import (
    assign_deterministic_filenames,
    classify_non_memory_item,
)

_GPS_INHERIT_WINDOW_SEC = 2 * 3600
_NIGHT_MERGE_GAP_HOURS = 6.0
_MIN_BASE_ZONE_DAYS = 10
GeoFn = Callable[[float | None, float | None], str | None]


def _same_zone(
    loc_a: str | None,
    coords_a: tuple[float, float] | None,
    loc_b: str | None,
    coords_b: tuple[float, float] | None,
    gps_distance_km: float,
) -> bool:
    if coords_a is not None and coords_b is not None:
        return haversine_km(coords_a[0], coords_a[1], coords_b[0], coords_b[1]) <= gps_distance_km
    if loc_a and loc_b:
        return loc_a == loc_b
    return True


def _inherit_gps_locations(
    dated_items: list[tuple[datetime, ClusterItem]],
    geocode_fn: GeoFn,
) -> tuple[dict[str, tuple[float, float] | None], dict[str, str | None]]:
    eff_coords: dict[str, tuple[float, float] | None] = {}
    eff_loc: dict[str, str | None] = {}
    anchors: list[tuple[datetime, ClusterItem, str | None]] = []
    for dt, item in dated_items:
        if item.latitude is not None and item.longitude is not None:
            loc = geocode_fn(item.latitude, item.longitude)
            eff_coords[item.id] = (item.latitude, item.longitude)
            eff_loc[item.id] = loc
            anchors.append((dt, item, loc))
        else:
            eff_coords[item.id] = None
            eff_loc[item.id] = None

    for dt, item in dated_items:
        if eff_coords[item.id] is not None:
            continue
        best: tuple[float, ClusterItem, str | None] | None = None
        for a_dt, a_item, a_loc in anchors:
            if a_dt.date() != dt.date():
                continue
            diff = abs((a_dt - dt).total_seconds())
            if diff <= _GPS_INHERIT_WINDOW_SEC and (best is None or diff < best[0]):
                best = (diff, a_item, a_loc)
        if best is not None:
            _, a_item, a_loc = best
            eff_coords[item.id] = (a_item.latitude, a_item.longitude)  # type: ignore[assignment]
            eff_loc[item.id] = a_loc
    return eff_coords, eff_loc


def _should_merge_cluster(
    cur: dict[str, Any],
    dt: datetime,
    loc: str | None,
    coords: tuple[float, float] | None,
    time_gap_hours: float,
    gps_distance_km: float,
) -> bool:
    prev_dt: datetime = cur["end_dt"]
    gap_hours = (dt - prev_dt).total_seconds() / 3600.0
    same = _same_zone(cur["location_label"], cur["coords"], loc, coords, gps_distance_km)
    limit = time_gap_hours if dt.date() == prev_dt.date() else _NIGHT_MERGE_GAP_HOURS
    return gap_hours <= limit and same if dt.date() == prev_dt.date() else gap_hours < limit and same


def _build_temporal_clusters(
    dated_items: list[tuple[datetime, ClusterItem]],
    eff_coords: dict[str, tuple[float, float] | None],
    eff_loc: dict[str, str | None],
    time_gap_hours: float,
    gps_distance_km: float,
) -> list[dict[str, Any]]:
    clusters: list[dict[str, Any]] = []
    for dt, item in dated_items:
        coords, loc = eff_coords[item.id], eff_loc[item.id]
        if clusters and _should_merge_cluster(clusters[-1], dt, loc, coords, time_gap_hours, gps_distance_km):
            cur = clusters[-1]
            cur["items"].append(item)
            cur["end_dt"] = dt
            cur["end_date"] = dt.date()
            cur["location_label"] = cur["location_label"] or loc
            cur["coords"] = cur["coords"] or coords
        else:
            clusters.append(
                {
                    "start_dt": dt,
                    "end_dt": dt,
                    "start_date": dt.date(),
                    "end_date": dt.date(),
                    "location_label": loc,
                    "coords": coords,
                    "items": [item],
                }
            )
    return clusters


def _compute_base_zone(
    dated_items: list[tuple[datetime, ClusterItem]],
    eff_coords: dict[str, tuple[float, float] | None],
    eff_loc: dict[str, str | None],
) -> str | None:
    gps_days: set[date] = {dt.date() for dt, it in dated_items if eff_coords[it.id] is not None}
    loc_counts: Counter[str] = Counter(
        loc for _, it in dated_items if (loc := eff_loc[it.id]) and not loc.startswith("GPS ")
    )
    if len(gps_days) >= _MIN_BASE_ZONE_DAYS and loc_counts:
        return loc_counts.most_common(1)[0][0]
    return None


def _group_multiday_trips(clusters: list[dict[str, Any]], base_zone: str | None) -> list[dict[str, Any]]:
    final_groups: list[dict[str, Any]] = []
    idx = 0
    while idx < len(clusters):
        c = clusters[idx]
        c_loc = c["location_label"]
        is_away = bool(base_zone and c_loc and not c_loc.startswith("GPS ") and c_loc != base_zone)
        if is_away:
            trip = [c]
            j = idx + 1
            while j < len(clusters):
                nxt = clusters[j]
                if nxt["location_label"] == c_loc and (nxt["start_date"] - trip[-1]["end_date"]).days <= 1:
                    trip.append(nxt)
                    j += 1
                else:
                    break
            span_days = (trip[-1]["end_date"] - trip[0]["start_date"]).days + 1
            if span_days >= 2 and len(trip) >= 2:
                final_groups.append(
                    {
                        "kind": "trip",
                        "start_dt": trip[0]["start_dt"],
                        "end_dt": trip[-1]["end_dt"],
                        "location_label": c_loc,
                        "items": [it for tc in trip for it in tc["items"]],
                    }
                )
                idx = j
                continue
        final_groups.append({"kind": "event", **c})
        idx += 1
    return final_groups


def _clean_city_name(location_label: str) -> str:
    return location_label.split(",")[0].strip() or location_label


def _resolve_folder_for_group(grp: dict[str, Any]) -> tuple[str, str]:
    start_dt: datetime = grp["start_dt"]
    loc_label: str | None = grp["location_label"]
    grp_items: list[ClusterItem] = grp["items"]
    year, ym = start_dt.strftime("%Y"), start_dt.strftime("%Y-%m")
    ai_lbl = next((it.ai_label for it in grp_items if it.ai_label), None)
    loc_event = _clean_city_name(loc_label) if (loc_label and not loc_label.startswith("GPS ")) else None
    if grp["kind"] == "trip":
        safe = re.sub(r'[<>:"/\\|?*]', "_", loc_event or "Viaje").strip()
        return f"01_Recuerdos/{year}/{ym} - {safe}", "multiday_trip"
    if ai_lbl or loc_event:
        safe = re.sub(r'[<>:"/\\|?*]', "_", ai_lbl or loc_event or "").strip()
        return f"01_Recuerdos/{year}/{ym} - {safe}", "clustered"
    return f"01_Recuerdos/{year}/{ym}", "clustered"


def cluster_and_stage_items(
    items: list[ClusterItem],
    time_gap_hours: float = 4.0,
    gps_distance_km: float = 25.0,
    separate_captures: bool = True,
    geocode_fn: GeoFn | None = None,
) -> dict[str, dict[str, Any]]:
    """Assign target_folder under 4 clean roots and deterministic target_filename."""
    from photo_organizer.adapters.geocoder import offline_reverse_geocode

    geo = geocode_fn or offline_reverse_geocode
    staged: dict[str, dict[str, Any]] = {}
    dated_items: list[tuple[datetime, ClusterItem]] = []
    for item in items:
        dt = parse_iso_dt(item.captured_at)
        non_mem = classify_non_memory_item(item, dt, separate_captures=separate_captures)
        if non_mem is not None:
            staged[item.id] = non_mem
        elif dt is not None:
            dated_items.append((dt, item))

    dated_items.sort(key=lambda pair: (pair[0], pair[1].sha256, pair[1].source_path))
    eff_coords, eff_loc = _inherit_gps_locations(dated_items, geo)
    clusters = _build_temporal_clusters(dated_items, eff_coords, eff_loc, time_gap_hours, gps_distance_km)
    base_zone = _compute_base_zone(dated_items, eff_coords, eff_loc)
    for grp in _group_multiday_trips(clusters, base_zone):
        target_folder, route_reason = _resolve_folder_for_group(grp)
        for it in grp["items"]:
            staged[it.id] = {
                "target_folder": target_folder,
                "location_label": eff_loc.get(it.id, grp["location_label"]),
                "route_reason": route_reason,
            }

    assign_deterministic_filenames(items, staged)
    return staged
