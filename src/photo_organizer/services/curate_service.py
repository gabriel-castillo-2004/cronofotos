"""Swipe curation service: real-time decisions, undo, queue, and quarantine apply."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

from photo_organizer.config import OrganizerConfig, normalize_win_path
from photo_organizer.db import open_connection
from photo_organizer.services.catalog_service import _normalize_exported_folder
from photo_organizer.services.quarantine_service import (
    active_export_dirs,
    empty_quarantine,
    list_quarantined_items,
    move_file,
    refresh_active_catalogs,
    resolve_media_file_path,
    restore_file_from_quarantine,
    restore_quarantined_items,
    safe_rel_media_path,
)

__all__ = [
    "apply_swipe_curation",
    "empty_quarantine",
    "get_curate_queue",
    "list_quarantined_items",
    "record_curate_decision",
    "resolve_media_file_path",
    "restore_quarantined_items",
    "undo_last_curation",
]


def _quarantine_one_item(cfg: OrganizerConfig, rel: Path) -> tuple[int, int]:
    """Move from export_dir (or mirror fallback) to quarantine_dir and delete Drive mirror copy."""
    moved = 0
    deleted_mirror = 0
    q_dst = cfg.quarantine_dir / rel
    exp_src = cfg.export_dir / rel
    mirror_dir = cfg.drive_mirror_dir
    same_mirror = (
        mirror_dir is not None
        and os.path.normcase(str(normalize_win_path(mirror_dir)))
        == os.path.normcase(str(normalize_win_path(cfg.export_dir)))
    )
    mirror_src = (mirror_dir / rel) if (mirror_dir is not None and not same_mirror) else None

    if exp_src.is_file():
        if move_file(exp_src, q_dst):
            moved += 1
        if mirror_src is not None and mirror_src.is_file():
            try:
                mirror_src.unlink()
                deleted_mirror += 1
            except OSError:
                pass
    elif mirror_src is not None and mirror_src.is_file() and move_file(mirror_src, q_dst):
        moved += 1
    return moved, deleted_mirror


def _backup_db_to_mirror(db_path: Path, cfg: OrganizerConfig) -> str | None:
    mirror = cfg.drive_mirror_dir
    if mirror is None or not mirror.exists():
        return None
    backup_dir = mirror / "_respaldo_db"
    backup_dir.mkdir(parents=True, exist_ok=True)
    dst_db = backup_dir / "organizer.db"
    src_conn = sqlite3.connect(db_path)
    dst_conn = sqlite3.connect(dst_db)
    try:
        with dst_conn:
            src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    return str(dst_db)


def record_curate_decision(db_path: Path, item_id: str, decision: str) -> dict[str, Any]:
    """Persist a Swipe decision ('KEEP' or 'PENDING_QUARANTINE') immediately in SQLite."""
    norm_dec = decision.strip().upper()
    if norm_dec not in {"KEEP", "PENDING_QUARANTINE"}:
        raise ValueError("decision must be KEEP or PENDING_QUARANTINE")
    conn = open_connection(db_path)
    try:
        cur = conn.execute(
            "UPDATE media_items SET curation_status = ?, reviewed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
            "WHERE id = ?",
            (norm_dec, str(item_id).strip()),
        )
        conn.commit()
        updated = cur.rowcount
    finally:
        conn.close()
    return {"updated": updated, "item_id": str(item_id), "curation_status": norm_dec}


def undo_last_curation(
    db_path: Path,
    cfg: OrganizerConfig,
    *,
    folder: str | None = None,
    job_id: str | None = None,
) -> dict[str, Any]:
    """Revert the most recently reviewed item back to UNREVIEWED (restoring from quarantine if needed)."""
    where = "reviewed_at IS NOT NULL AND curation_status IN ('KEEP', 'PENDING_QUARANTINE', 'QUARANTINED')"
    params: list[Any] = []
    if job_id:
        where += " AND job_id = ?"
        params.append(job_id)
    if folder and folder != "__ALL__":
        where += " AND (target_folder = ? OR REPLACE(target_folder, '01_Recuerdos/', '') = ?)"
        params.extend([folder, _normalize_exported_folder(folder)])

    conn = open_connection(db_path)
    try:
        row = conn.execute(
            f"SELECT id, target_folder, target_filename, ext, captured_at, export_state, "
            f"size_bytes, curation_status FROM media_items WHERE {where} "
            "ORDER BY reviewed_at DESC, rowid DESC LIMIT 1",
            params,
        ).fetchone()
        if row is None:
            return {"restored": False, "item": None}

        prev_status = str(row["curation_status"])
        conn.execute(
            "UPDATE media_items SET export_state = CASE WHEN export_state = 'QUARANTINED' THEN 'EXPORTED' "
            "ELSE export_state END, curation_status = 'UNREVIEWED', reviewed_at = NULL WHERE id = ?",
            (row["id"],),
        )
        conn.commit()
    finally:
        conn.close()

    if prev_status == "QUARANTINED":
        rel = safe_rel_media_path(row["target_folder"], row["target_filename"])
        roots = active_export_dirs(cfg)
        if rel is not None:
            restore_file_from_quarantine(cfg, roots, rel)
        refresh_active_catalogs(db_path, roots)

    item_dict = dict(row)
    item_dict["curation_status"] = "UNREVIEWED"
    item_dict["export_state"] = "EXPORTED" if prev_status == "QUARANTINED" else item_dict["export_state"]
    item_dict["preview_url"] = f"/api/media/{item_dict['id']}/file"
    return {"restored": True, "previous_status": prev_status, "item": item_dict}


def apply_swipe_curation(
    db_path: Path,
    cfg: OrganizerConfig,
    discard_ids: list[str],
    job_id: str | None = None,
) -> dict[str, Any]:
    """Move discarded or PENDING_QUARANTINE items to quarantine_dir, clean mirror, refresh catalogs & backup DB."""
    unique_ids = list(dict.fromkeys(str(i).strip() for i in discard_ids if str(i).strip()))
    conn = open_connection(db_path)
    try:
        if not unique_ids:
            q_sql = "SELECT id FROM media_items WHERE curation_status = 'PENDING_QUARANTINE'"
            q_params: list[Any] = []
            if job_id:
                q_sql += " AND job_id = ?"
                q_params.append(job_id)
            unique_ids = [str(r["id"]) for r in conn.execute(q_sql, q_params).fetchall()]

        if not unique_ids:
            return {"quarantined_count": 0, "moved_files": 0, "deleted_mirror_files": 0, "catalogs_updated": []}

        placeholders = ",".join("?" for _ in unique_ids)
        params: list[Any] = list(unique_ids)
        job_clause = " AND job_id = ?" if job_id else ""
        if job_id:
            params.append(job_id)

        rows = conn.execute(
            f"SELECT id, target_folder, target_filename FROM media_items WHERE id IN ({placeholders}){job_clause}",
            params,
        ).fetchall()
        conn.execute(
            f"UPDATE media_items SET export_state = 'QUARANTINED', curation_status = 'QUARANTINED', "
            f"is_duplicate = 0, reviewed_at = COALESCE(reviewed_at, strftime('%Y-%m-%dT%H:%M:%fZ', 'now')) "
            f"WHERE id IN ({placeholders}){job_clause}",
            params,
        )
        conn.commit()
    finally:
        conn.close()

    moved_files = 0
    deleted_mirror = 0
    for r in rows:
        rel = safe_rel_media_path(r["target_folder"], r["target_filename"])
        if rel is not None:
            m, d = _quarantine_one_item(cfg, rel)
            moved_files += m
            deleted_mirror += d

    catalogs_updated = refresh_active_catalogs(db_path, active_export_dirs(cfg))
    db_backup = _backup_db_to_mirror(db_path, cfg)
    return {
        "quarantined_count": len(rows),
        "moved_files": moved_files,
        "deleted_mirror_files": deleted_mirror,
        "catalogs_updated": catalogs_updated,
        "db_backup": db_backup,
    }


def _resolve_active_job_id(conn: Any, job_id: str | None) -> str | None:
    if job_id:
        return job_id
    row = conn.execute(
        "SELECT job_id FROM media_items WHERE is_duplicate = 0 "
        "AND export_state IN ('EXPORTED', 'VERIFIED', 'PENDING_EXPORT') "
        "ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    return str(row["job_id"]) if row else None


def get_curate_queue(
    db_path: Path,
    cfg: OrganizerConfig,
    *,
    folder: str | None = None,
    job_id: str | None = None,
    page: int = 1,
    page_size: int = 200,
    include_kept: bool = False,
) -> dict[str, Any]:
    """Load active media queue, folder scopes, and persisted review counts from SQLite."""
    conn = open_connection(db_path)
    try:
        resolved_job = _resolve_active_job_id(conn, job_id)
        base_where = (
            "is_duplicate = 0 AND export_state IN ('EXPORTED', 'VERIFIED', 'PENDING_EXPORT') "
            "AND target_folder NOT LIKE '_Duplicados%' AND target_folder NOT LIKE '_Omitidos%'"
        )
        base_params: list[Any] = [resolved_job] if resolved_job else []
        if resolved_job:
            base_where += " AND job_id = ?"

        curation_filter = (
            "curation_status IN ('UNREVIEWED', 'KEEP')" if include_kept else "curation_status = 'UNREVIEWED'"
        )
        folder_rows = conn.execute(
            f"SELECT target_folder, COUNT(*) AS cnt FROM media_items WHERE {base_where} AND {curation_filter} "
            "GROUP BY target_folder ORDER BY target_folder ASC",
            base_params,
        ).fetchall()
        folders = [{"folder": str(r["target_folder"]), "count": int(r["cnt"])} for r in folder_rows]

        counts_sql = (
            "SELECT "
            "SUM(CASE WHEN curation_status = 'PENDING_QUARANTINE' THEN 1 ELSE 0 END) AS pq_cnt, "
            "SUM(CASE WHEN curation_status = 'KEEP' THEN 1 ELSE 0 END) AS keep_cnt "
            "FROM media_items WHERE is_duplicate = 0"
            + (" AND job_id = ?" if resolved_job else "")
        )
        cnt_row = conn.execute(counts_sql, base_params).fetchone()

        where = f"{base_where} AND {curation_filter}"
        params = list(base_params)
        if folder and folder != "__ALL__":
            where += " AND (target_folder = ? OR REPLACE(target_folder, '01_Recuerdos/', '') = ?)"
            params.extend([folder, _normalize_exported_folder(folder)])

        total_row = conn.execute(f"SELECT COUNT(*) AS cnt FROM media_items WHERE {where}", params).fetchone()
        total_items = int(total_row["cnt"]) if total_row else 0
        offset = max(0, (max(1, page) - 1) * max(1, page_size))
        rows = conn.execute(
            f"SELECT id, target_folder, target_filename, ext, captured_at, export_state, size_bytes, curation_status "
            f"FROM media_items WHERE {where} "
            "ORDER BY COALESCE(captured_at, '') DESC, target_filename ASC LIMIT ? OFFSET ?",
            [*params, max(1, page_size), offset],
        ).fetchall()
    finally:
        conn.close()

    return {
        "job_id": resolved_job,
        "export_dir": str(cfg.export_dir),
        "total_items": total_items,
        "pending_quarantine_count": int(cnt_row["pq_cnt"] or 0) if cnt_row else 0,
        "kept_count": int(cnt_row["keep_cnt"] or 0) if cnt_row else 0,
        "page": max(1, page),
        "page_size": max(1, page_size),
        "folders": folders,
        "items": [{**dict(r), "preview_url": f"/api/media/{r['id']}/file"} for r in rows],
    }
