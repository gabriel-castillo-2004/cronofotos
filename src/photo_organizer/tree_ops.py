"""SQLite-backed tree iteration operations (recluster, rename, merge, split)."""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from photo_organizer.clustering import (
    ClusterItem,
    cluster_and_stage_items,
    haversine_km,
    offline_reverse_geocode,
)
from photo_organizer.db import recompute_filenames

_UNSAFE_WIN_CHARS = re.compile(r'[<>:"/\\|?*]')


def _clean_segment(name: str) -> str:
    return _UNSAFE_WIN_CHARS.sub("_", name).strip() or "Grupo"


def rename_tree_folder(
    conn: sqlite3.Connection, job_id: str, old_folder: str, new_folder: str
) -> dict[str, Any]:
    """Rename an exact folder or path prefix and mark items as manually curated."""
    clean_old = old_folder.strip().strip("/\\")
    clean_new = new_folder.strip().strip("/\\")
    rows = conn.execute(
        """
        SELECT DISTINCT target_folder FROM media_items
        WHERE job_id = ? AND (target_folder = ? OR target_folder LIKE ? || '/%')
        """,
        (job_id, clean_old, clean_old),
    ).fetchall()
    affected: list[str] = []
    for row in rows:
        tf = str(row["target_folder"])
        suffix = tf[len(clean_old) :]
        updated_tf = f"{clean_new}{suffix}"
        conn.execute(
            """
            UPDATE media_items
            SET target_folder = ?, target_filename = 'ren_' || id || ext, is_manual_folder = 1
            WHERE job_id = ? AND target_folder = ?
            """,
            (updated_tf, job_id, tf),
        )
        affected.append(updated_tf)

    conn.execute(
        "UPDATE OR IGNORE custom_folders SET folder = ? WHERE job_id = ? AND folder = ?",
        (clean_new, job_id, clean_old),
    )
    conn.execute(
        "DELETE FROM custom_folders WHERE job_id = ? AND folder = ?",
        (job_id, clean_old),
    )
    total = sum(recompute_filenames(conn, job_id, tf) for tf in sorted(set(affected)))
    return {"folder": clean_new, "updated": total}


def merge_tree_folders(
    conn: sqlite3.Connection,
    job_id: str,
    from_folders: list[str],
    to_folder: str,
) -> dict[str, Any]:
    """Merge one or more folders into to_folder and mark items as manually curated."""
    clean_to = to_folder.strip().strip("/\\")
    sources = [f.strip().strip("/\\") for f in from_folders if f.strip().strip("/\\") != clean_to]
    if not sources:
        return {"merged": [], "into": clean_to, "updated": 0}
    placeholders = ",".join("?" for _ in sources)
    conn.execute(
        f"""
        UPDATE media_items
        SET target_folder = ?, target_filename = 'mrg_' || id || ext, is_manual_folder = 1
        WHERE job_id = ? AND target_folder IN ({placeholders})
        """,  # noqa: S608
        (clean_to, job_id, *sources),
    )
    conn.execute(
        f"DELETE FROM custom_folders WHERE job_id = ? AND folder IN ({placeholders})",  # noqa: S608
        (job_id, *sources),
    )
    count = recompute_filenames(conn, job_id, clean_to)
    return {"merged": sources, "into": clean_to, "updated": count}


def split_tree_folder(
    conn: sqlite3.Connection,
    job_id: str,
    folder: str,
    *,
    mode: str = "day",
    gps_distance_km: float = 10.0,
) -> dict[str, Any]:
    """Split a folder into subfolders by capture day or GPS location jump."""
    clean_folder = folder.strip().strip("/\\")
    rows = conn.execute(
        """
        SELECT id, ext, captured_at, latitude, longitude, source_path
        FROM media_items
        WHERE job_id = ? AND target_folder = ?
        ORDER BY COALESCE(captured_at, '') ASC, source_path ASC
        """,
        (job_id, clean_folder),
    ).fetchall()
    if not rows:
        return {"folder": clean_folder, "mode": mode, "created_folders": [], "updated": 0}

    created: set[str] = set()
    last_coords: tuple[float, float] | None = None
    gps_idx = 0
    for row in rows:
        if mode == "gps":
            lat, lon = row["latitude"], row["longitude"]
            if lat is not None and lon is not None:
                if last_coords is None or haversine_km(last_coords[0], last_coords[1], lat, lon) > gps_distance_km:
                    gps_idx += 1
                last_coords = (float(lat), float(lon))
                loc = offline_reverse_geocode(lat, lon) or f"Zona_{gps_idx}"
                sub = _clean_segment(loc.split(",")[0].strip() or f"Zona_{gps_idx}")
            else:
                sub = "Sin_Ubicacion"
        else:
            cap = str(row["captured_at"] or "")
            sub = cap[:10] if len(cap) >= 10 else "Sin_Fecha"

        new_tf = f"{clean_folder}/{sub}"
        created.add(new_tf)
        conn.execute(
            """
            UPDATE media_items
            SET target_folder = ?, target_filename = 'spl_' || id || ext, is_manual_folder = 1
            WHERE id = ?
            """,
            (new_tf, row["id"]),
        )

    for tf in sorted(created):
        recompute_filenames(conn, job_id, tf)
    return {
        "folder": clean_folder,
        "mode": mode,
        "created_folders": sorted(created),
        "updated": len(rows),
    }


def _row_to_cluster_item(row: sqlite3.Row) -> ClusterItem:
    meta: dict[str, Any] = {}
    if row["metadata_json"]:
        try:
            parsed = json.loads(str(row["metadata_json"]))
            if isinstance(parsed, dict):
                meta = parsed
        except ValueError:
            meta = {}
    has_camera = bool(meta.get("Make") or meta.get("Model"))
    dur_raw = meta.get("Duration")
    duration_sec = float(dur_raw) if isinstance(dur_raw, (int, float)) else None
    return ClusterItem(
        id=str(row["id"]),
        source_path=str(row["source_path"]),
        ext=str(row["ext"]),
        sha256=str(row["sha256"] or ""),
        is_duplicate=bool(row["is_duplicate"]),
        captured_at=row["captured_at"],
        latitude=row["latitude"],
        longitude=row["longitude"],
        route_reason=row["route_reason"],
        has_camera_exif=has_camera,
        file_size=int(row["size_bytes"] or 0),
        duration_sec=duration_sec,
    )


def recluster_tree_from_db(
    conn: sqlite3.Connection,
    job_id: str,
    *,
    time_gap_hours: float = 24.0,
    gps_distance_km: float = 25.0,
    separate_captures: bool = True,
    preserve_manual: bool = True,
) -> dict[str, Any]:
    """Recompute target_folder and target_filename from stored SQLite metadata."""
    rows = conn.execute(
        """
        SELECT id, source_path, ext, size_bytes, sha256, is_duplicate,
               captured_at, latitude, longitude, metadata_json,
               route_reason, target_folder, is_manual_folder
        FROM media_items
        WHERE job_id = ?
        """,
        (job_id,),
    ).fetchall()

    manual_rows = [r for r in rows if preserve_manual and r["is_manual_folder"]]
    auto_rows = [r for r in rows if not (preserve_manual and r["is_manual_folder"])]
    if not auto_rows:
        return {"job_id": job_id, "reclustered": 0, "preserved_manual": len(manual_rows)}

    cluster_inputs = [_row_to_cluster_item(r) for r in auto_rows]
    staged = cluster_and_stage_items(
        cluster_inputs,
        time_gap_hours=time_gap_hours,
        gps_distance_km=gps_distance_km,
        separate_captures=separate_captures,
    )

    # Clear target_filename first to avoid UNIQUE(job_id, target_folder, target_filename) collisions
    for r in auto_rows:
        conn.execute(
            "UPDATE media_items SET target_filename = 'rcl_' || id || ext WHERE id = ?",
            (r["id"],),
        )

    touched_folders: set[str] = set()
    for r in auto_rows:
        info = staged[str(r["id"])]
        tf = str(info["target_folder"])
        touched_folders.add(tf)
        conn.execute(
            """
            UPDATE media_items
            SET target_folder = ?, target_filename = ?, location_label = ?,
                route_reason = ?, is_manual_folder = 0
            WHERE id = ?
            """,
            (
                tf,
                info["target_filename"],
                info["location_label"],
                info["route_reason"],
                r["id"],
            ),
        )

    manual_folders = {str(r["target_folder"]) for r in manual_rows}
    for overlap in touched_folders & manual_folders:
        recompute_filenames(conn, job_id, overlap)

    return {
        "job_id": job_id,
        "reclustered": len(auto_rows),
        "preserved_manual": len(manual_rows),
    }
