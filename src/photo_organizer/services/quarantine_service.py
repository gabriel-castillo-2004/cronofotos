"""Quarantine management helpers: list, restore, empty, and resolve media paths."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from photo_organizer.config import OrganizerConfig, normalize_win_path
from photo_organizer.db import open_connection
from photo_organizer.services.catalog_service import _normalize_exported_folder, generate_master_catalog


def active_export_dirs(cfg: OrganizerConfig) -> list[Path]:
    """Return distinct configured export and optional Drive mirror directories."""
    roots: list[Path] = []
    seen: set[str] = set()
    for candidate in (cfg.export_dir, cfg.drive_mirror_dir):
        if candidate is None:
            continue
        norm_key = os.path.normcase(str(normalize_win_path(candidate)))
        if norm_key not in seen:
            seen.add(norm_key)
            roots.append(candidate)
    return roots


def safe_rel_media_path(target_folder: str | None, target_filename: str | None) -> Path | None:
    """Build a relative exported path without allowing directory traversal."""
    folder = _normalize_exported_folder(str(target_folder or ""))
    filename = Path(str(target_filename or "")).name
    if not folder or not filename:
        return None
    rel = Path(folder) / filename
    if ".." in rel.parts:
        return None
    return rel


def move_file(src: Path, dst: Path) -> bool:
    """Move a file safely across directories or drives."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.move(str(src), str(dst))
        return True
    except OSError:
        return False


def refresh_active_catalogs(db_path: Path, roots: list[Path]) -> list[str]:
    """Regenerate master MD/JSON catalogs in all existing active export roots."""
    updated: list[str] = []
    for root in roots:
        if root.exists():
            generate_master_catalog(db_path, root)
            updated.append(str(root))
    return updated


def restore_file_from_quarantine(cfg: OrganizerConfig, roots: list[Path], rel: Path) -> bool:
    """Move one file from quarantine_dir back to active export root(s)."""
    primary = next((r for r in roots if r.exists()), cfg.export_dir)
    q_src = cfg.quarantine_dir / rel
    if not q_src.is_file() or not move_file(q_src, primary / rel):
        return False
    for extra in roots:
        if extra != primary and extra.exists():
            (extra / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(primary / rel, extra / rel)
    return True


def list_quarantined_items(db_path: Path, job_id: str | None = None) -> dict[str, Any]:
    """List items currently in QUARANTINED state."""
    conn = open_connection(db_path)
    try:
        sql = (
            "SELECT id, target_folder, target_filename, ext, captured_at, size_bytes "
            "FROM media_items WHERE export_state = 'QUARANTINED'"
        )
        params: tuple[Any, ...] = ()
        if job_id:
            sql += " AND job_id = ?"
            params = (job_id,)
        sql += " ORDER BY COALESCE(captured_at, '') DESC, target_filename ASC"
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()
    return {"items": rows, "total": len(rows)}


def restore_quarantined_items(
    db_path: Path,
    cfg: OrganizerConfig,
    item_ids: list[str],
    job_id: str | None = None,
) -> dict[str, Any]:
    """Restore quarantined items back to active tree (EXPORTED) and regenerate catalogs."""
    unique_ids = list(dict.fromkeys(str(i).strip() for i in item_ids if str(i).strip()))
    if not unique_ids:
        return {"restored_count": 0, "moved_files": 0, "catalogs_updated": []}

    placeholders = ",".join("?" for _ in unique_ids)
    params: list[Any] = list(unique_ids)
    job_clause = " AND job_id = ?" if job_id else ""
    if job_id:
        params.append(job_id)

    conn = open_connection(db_path)
    try:
        rows = conn.execute(
            f"SELECT id, target_folder, target_filename FROM media_items "
            f"WHERE export_state = 'QUARANTINED' AND id IN ({placeholders}){job_clause}",
            params,
        ).fetchall()
        conn.execute(
            f"UPDATE media_items SET export_state = 'EXPORTED', curation_status = 'UNREVIEWED', reviewed_at = NULL "
            f"WHERE export_state = 'QUARANTINED' AND id IN ({placeholders}){job_clause}",
            params,
        )
        conn.commit()
    finally:
        conn.close()

    roots = active_export_dirs(cfg)
    moved = 0
    for r in rows:
        rel = safe_rel_media_path(r["target_folder"], r["target_filename"])
        if rel is not None and restore_file_from_quarantine(cfg, roots, rel):
            moved += 1

    catalogs_updated = refresh_active_catalogs(db_path, roots)
    return {"restored_count": len(rows), "moved_files": moved, "catalogs_updated": catalogs_updated}


def empty_quarantine(db_path: Path, cfg: OrganizerConfig, job_id: str | None = None) -> dict[str, Any]:
    """Permanently delete files in quarantine_dir and mark QUARANTINED rows as EXCLUDED."""
    deleted_files = 0
    if cfg.quarantine_dir.is_dir():
        for root_dir, _, filenames in os.walk(cfg.quarantine_dir, topdown=False):
            for fn in filenames:
                try:
                    (Path(root_dir) / fn).unlink()
                    deleted_files += 1
                except OSError:
                    pass
            if Path(root_dir) != cfg.quarantine_dir:
                try:
                    Path(root_dir).rmdir()
                except OSError:
                    pass

    conn = open_connection(db_path)
    try:
        if job_id:
            cur = conn.execute(
                "UPDATE media_items SET export_state = 'EXCLUDED', curation_status = 'UNREVIEWED' "
                "WHERE export_state = 'QUARANTINED' AND job_id = ?",
                (job_id,),
            )
        else:
            cur = conn.execute(
                "UPDATE media_items SET export_state = 'EXCLUDED', curation_status = 'UNREVIEWED' "
                "WHERE export_state = 'QUARANTINED'"
            )
        conn.commit()
        excluded_count = cur.rowcount
    finally:
        conn.close()
    return {"excluded_count": excluded_count, "deleted_files": deleted_files}


def resolve_media_file_path(db_path: Path, cfg: OrganizerConfig, item_id: str) -> Path | None:
    """Resolve an existing media file path from export_dir, drive_mirror_dir, quarantine_dir, or source_path."""
    conn = open_connection(db_path)
    try:
        row = conn.execute(
            "SELECT source_path, target_folder, target_filename FROM media_items WHERE id = ?",
            (item_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    rel = safe_rel_media_path(row["target_folder"], row["target_filename"])
    if rel is not None:
        for root in (*active_export_dirs(cfg), cfg.quarantine_dir):
            candidate = root / rel
            if candidate.is_file():
                return candidate
    src = Path(str(row["source_path"] or ""))
    return src if src.is_file() else None
