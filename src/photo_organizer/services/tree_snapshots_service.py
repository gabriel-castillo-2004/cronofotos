"""Tree snapshot versioning and generic Takeout folder name cleanup services."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from photo_organizer.adapters.geocoder import offline_reverse_geocode
from photo_organizer.db import open_connection, recompute_filenames
from photo_organizer.domain.taxonomy import clean_generic_folder_name
from photo_organizer.services.smart_albums_service import ApiError


def clean_generic_tree_names(db_path: Path, job_id: str) -> dict[str, Any]:
    """Normalize generic 'Google Fotos' / 'Takeout' / 'Camera' suffixes in existing tree."""
    conn = open_connection(db_path)
    updated = 0
    touched: set[str] = set()
    try:
        rows = conn.execute(
            "SELECT id, target_folder, location_label, latitude, longitude "
            "FROM media_items WHERE job_id = ? AND target_folder LIKE '01_Recuerdos/% - %'",
            (job_id,),
        ).fetchall()
        with conn:
            for row in rows:
                loc = row["location_label"]
                if not loc and row["latitude"] is not None and row["longitude"] is not None:
                    loc = offline_reverse_geocode(row["latitude"], row["longitude"], db_path=db_path)
                cleaned = clean_generic_folder_name(str(row["target_folder"]), loc)
                if cleaned != row["target_folder"]:
                    conn.execute(
                        "UPDATE media_items SET target_folder = ?, target_filename = '__clean_tmp_' || id WHERE id = ?",
                        (cleaned, row["id"]),
                    )
                    touched.add(cleaned)
                    updated += 1
            for tf in sorted(touched):
                recompute_filenames(conn, job_id, tf)
    finally:
        conn.close()
    return {"job_id": job_id, "updated": updated, "folders_cleaned": len(touched)}


def list_tree_snapshots(db_path: Path, job_id: str | None = None) -> dict[str, Any]:
    """List saved tree snapshots for a job (or all jobs if job_id is omitted)."""
    conn = open_connection(db_path)
    try:
        if job_id:
            rows = conn.execute(
                "SELECT id, job_id, name, created_at, summary_json FROM tree_snapshots "
                "WHERE job_id = ? ORDER BY created_at DESC",
                (job_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, job_id, name, created_at, summary_json FROM tree_snapshots ORDER BY created_at DESC"
            ).fetchall()
        snapshots = [
            {
                "id": str(r["id"]),
                "job_id": str(r["job_id"]),
                "name": str(r["name"]),
                "created_at": str(r["created_at"]),
                "summary": json.loads(r["summary_json"] or "{}"),
            }
            for r in rows
        ]
        return {"snapshots": snapshots}
    finally:
        conn.close()


def create_tree_snapshot(db_path: Path, job_id: str, name: str) -> dict[str, Any]:
    """Save a snapshot of (id, target_folder, is_manual_folder, export_state) for job_id."""
    clean_name = (name or "").strip()
    if not clean_name:
        raise ApiError(400, "El nombre de la versión es obligatorio")
    snap_id = f"snap-{uuid.uuid4().hex[:10]}"
    now = datetime.now(timezone.utc).isoformat()
    conn = open_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT id, target_folder, is_manual_folder, export_state FROM media_items WHERE job_id = ?",
            (job_id,),
        ).fetchall()
        mapping = [
            [str(r["id"]), str(r["target_folder"]), int(r["is_manual_folder"]), str(r["export_state"])]
            for r in rows
        ]
        folders = {m[1] for m in mapping}
        summary = {"total_items": len(mapping), "folders_count": len(folders)}
        with conn:
            conn.execute(
                "INSERT INTO tree_snapshots (id, job_id, name, created_at, summary_json, mapping_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    snap_id,
                    job_id,
                    clean_name,
                    now,
                    json.dumps(summary, ensure_ascii=False),
                    json.dumps(mapping, ensure_ascii=False),
                ),
            )
    finally:
        conn.close()
    return {"id": snap_id, "job_id": job_id, "name": clean_name, "created_at": now, "summary": summary}


def restore_tree_snapshot(db_path: Path, snapshot_id: str) -> dict[str, Any]:
    """Restore target_folder, is_manual_folder, and export_state from a saved snapshot."""
    conn = open_connection(db_path)
    try:
        row = conn.execute(
            "SELECT id, job_id, name, mapping_json FROM tree_snapshots WHERE id = ?",
            (snapshot_id,),
        ).fetchone()
        if not row:
            raise ApiError(404, "Snapshot no encontrado")
        job_id = str(row["job_id"])
        mapping = json.loads(row["mapping_json"] or "[]")
        touched: set[str] = set()
        with conn:
            for item_id, tf, is_man, exp_state in mapping:
                conn.execute(
                    "UPDATE media_items SET target_folder = ?, is_manual_folder = ?, export_state = ?, "
                    "target_filename = '__snap_tmp_' || id WHERE job_id = ? AND id = ?",
                    (str(tf), int(is_man), str(exp_state), job_id, str(item_id)),
                )
                touched.add(str(tf))
            for tf in sorted(touched):
                recompute_filenames(conn, job_id, tf)
    finally:
        conn.close()
    return {"restored": True, "id": snapshot_id, "job_id": job_id, "name": str(row["name"]), "items": len(mapping)}
