"""Custom GPS places CRUD, batch triage classification, and dry-run export summary."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from photo_organizer.db import open_connection, recompute_filenames
from photo_organizer.services.smart_albums_service import ApiError


def list_custom_places(db_path: Path) -> dict[str, Any]:
    """Return all user-defined GPS places ordered by name."""
    conn = open_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT id, name, lat, lon, radius_km, created_at FROM custom_places ORDER BY name ASC"
        ).fetchall()
        return {"places": [dict(r) for r in rows]}
    finally:
        conn.close()


def add_custom_place(
    db_path: Path,
    name: str,
    lat: float,
    lon: float,
    radius_km: float = 1.0,
) -> dict[str, Any]:
    """Validate and insert a custom GPS place."""
    clean_name = (name or "").strip()
    if not clean_name:
        raise ApiError(400, "El nombre del lugar es obligatorio")
    radius = float(radius_km or 1.0)
    if radius <= 0:
        raise ApiError(400, "El radio debe ser mayor a 0 km")
    place_id = f"pl-{uuid.uuid4().hex[:10]}"
    now = datetime.now(timezone.utc).isoformat()
    conn = open_connection(db_path)
    try:
        with conn:
            conn.execute(
                "INSERT INTO custom_places (id, name, lat, lon, radius_km, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (place_id, clean_name, float(lat), float(lon), radius, now),
            )
    finally:
        conn.close()
    return {"id": place_id, "name": clean_name, "lat": float(lat), "lon": float(lon), "radius_km": radius}


def delete_custom_place(db_path: Path, place_id: str) -> dict[str, Any]:
    """Delete a custom GPS place by id."""
    conn = open_connection(db_path)
    try:
        with conn:
            cur = conn.execute("DELETE FROM custom_places WHERE id = ?", (place_id,))
        if cur.rowcount == 0:
            raise ApiError(404, "Lugar no encontrado")
    finally:
        conn.close()
    return {"deleted": True, "id": place_id}


def _resolve_target_folder_for_action(
    action: str,
    year_month: str | None,
    explicit_folder: str | None,
) -> str | None:
    if explicit_folder and explicit_folder.strip():
        return explicit_folder.strip().strip("/\\")
    ym = (year_month or "").strip()
    if len(ym) >= 7 and ym[4] == "-":
        year, ym_clean = ym[:4], ym[:7]
    elif len(ym) >= 4 and ym[:4].isdigit():
        year, ym_clean = ym[:4], f"{ym[:4]}-01"
    else:
        now = datetime.now(timezone.utc)
        year, ym_clean = f"{now.year:04d}", f"{now.year:04d}-{now.month:02d}"
    mapping = {
        "memories": f"01_Recuerdos/{year}/{ym_clean}",
        "captures": f"02_Capturas_y_Documentos/{year}",
        "social": f"03_Redes_y_Descargas/{year}",
    }
    return mapping.get(action)


def batch_classify_media(
    db_path: Path,
    job_id: str,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    """Batch-move or exclude media_items in SQLite without modifying source files."""
    if not items:
        return {"job_id": job_id, "updated": 0, "excluded": 0}
    conn = open_connection(db_path)
    updated = 0
    excluded = 0
    touched: set[str] = set()
    try:
        with conn:
            for entry in items:
                item_id = str(entry.get("item_id") or "").strip()
                action = str(entry.get("action") or "").strip().lower()
                if not item_id:
                    continue
                if action == "exclude":
                    cur = conn.execute(
                        "UPDATE media_items SET export_state = 'EXCLUDED', is_manual_folder = 1 "
                        "WHERE job_id = ? AND id = ?",
                        (job_id, item_id),
                    )
                    excluded += cur.rowcount
                    updated += cur.rowcount
                    continue
                target = _resolve_target_folder_for_action(
                    action,
                    entry.get("year_month"),
                    entry.get("target_folder"),
                )
                if not target:
                    continue
                cur = conn.execute(
                    "UPDATE media_items SET target_folder = ?, is_manual_folder = 1, "
                    "export_state = CASE WHEN export_state = 'EXCLUDED' THEN 'PENDING_EXPORT' ELSE export_state END "
                    "WHERE job_id = ? AND id = ?",
                    (target, job_id, item_id),
                )
                if cur.rowcount > 0:
                    touched.add(target)
                    updated += cur.rowcount
            for tf in sorted(touched):
                recompute_filenames(conn, job_id, tf)
    finally:
        conn.close()
    return {"job_id": job_id, "updated": updated, "excluded": excluded, "folders": sorted(touched)}


def get_export_summary(db_path: Path, job_id: str | None = None) -> dict[str, Any]:
    """Compute dry-run export counts and required disk space without copying files."""
    conn = open_connection(db_path)
    try:
        sql = (
            "SELECT id, dest_dir FROM jobs WHERE id = ?"
            if job_id
            else "SELECT id, dest_dir FROM jobs ORDER BY created_at DESC LIMIT 1"
        )
        job = conn.execute(sql, (job_id,) if job_id else ()).fetchone()
        if not job:
            raise ApiError(404, "No hay un trabajo escaneado para resumir")
        jid, dest_dir = str(job["id"]), str(job["dest_dir"])
        ready_row = conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(SUM(size_bytes), 0) AS bytes "
            "FROM media_items WHERE job_id = ? AND export_state = 'PENDING_EXPORT' "
            "AND is_duplicate = 0 AND is_placeholder = 0 "
            "AND target_folder NOT LIKE '_Revision_Manual%' "
            "AND target_folder NOT LIKE '_Omitidos%'",
            (jid,),
        ).fetchone()
        dups_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM media_items WHERE job_id = ? AND is_duplicate = 1",
            (jid,),
        ).fetchone()
        manual_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM media_items WHERE job_id = ? "
            "AND target_folder LIKE '_Revision_Manual%' AND export_state != 'EXCLUDED'",
            (jid,),
        ).fetchone()
    finally:
        conn.close()

    total_bytes = int(ready_row["bytes"] if ready_row else 0)
    return {
        "job_id": jid,
        "dest_dir": dest_dir,
        "ready_count": int(ready_row["cnt"] if ready_row else 0),
        "duplicates_count": int(dups_row["cnt"] if dups_row else 0),
        "manual_review_count": int(manual_row["cnt"] if manual_row else 0),
        "total_bytes": total_bytes,
        "total_mb": round(total_bytes / (1024 * 1024), 2),
        "total_gb": round(total_bytes / (1024 * 1024 * 1024), 3),
    }
