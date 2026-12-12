"""Swipe curation service: exclude discarded media, clean mirrored exports, and refresh catalogs."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from photo_organizer.config import OrganizerConfig, normalize_win_path
from photo_organizer.db import open_connection
from photo_organizer.services.catalog_service import _normalize_exported_folder, generate_master_catalog


def _active_export_dirs(cfg: OrganizerConfig) -> list[Path]:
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


def _safe_rel_media_path(target_folder: str | None, target_filename: str | None) -> Path | None:
    """Build a relative exported path without allowing directory traversal."""
    folder = _normalize_exported_folder(str(target_folder or ""))
    filename = Path(str(target_filename or "")).name
    if not folder or not filename:
        return None
    rel = Path(folder) / filename
    if ".." in rel.parts:
        return None
    return rel


def _delete_from_roots(roots: list[Path], target_folder: str | None, target_filename: str | None) -> int:
    rel = _safe_rel_media_path(target_folder, target_filename)
    if rel is None:
        return 0
    deleted = 0
    for root in roots:
        candidate = root / rel
        if candidate.is_file():
            try:
                candidate.unlink()
                deleted += 1
            except OSError:
                pass
    return deleted


def apply_swipe_curation(
    db_path: Path,
    cfg: OrganizerConfig,
    discard_ids: list[str],
    job_id: str | None = None,
) -> dict[str, Any]:
    """Mark discarded items as EXCLUDED, delete exported files, and regenerate active catalogs."""
    unique_ids = list(dict.fromkeys(str(i).strip() for i in discard_ids if str(i).strip()))
    if not unique_ids:
        return {"excluded_count": 0, "deleted_files": 0, "catalogs_updated": []}

    placeholders = ",".join("?" for _ in unique_ids)
    params: list[Any] = list(unique_ids)
    job_clause = " AND job_id = ?" if job_id else ""
    if job_id:
        params.append(job_id)

    conn = open_connection(db_path)
    try:
        rows = conn.execute(
            f"SELECT id, target_folder, target_filename FROM media_items WHERE id IN ({placeholders}){job_clause}",
            params,
        ).fetchall()
        conn.execute(
            f"UPDATE media_items SET export_state = 'EXCLUDED', is_duplicate = 0 "
            f"WHERE id IN ({placeholders}){job_clause}",
            params,
        )
        conn.commit()
    finally:
        conn.close()

    roots = _active_export_dirs(cfg)
    deleted_files = sum(_delete_from_roots(roots, r["target_folder"], r["target_filename"]) for r in rows)

    catalogs_updated: list[str] = []
    for root in roots:
        if root.exists():
            generate_master_catalog(db_path, root)
            catalogs_updated.append(str(root))

    return {
        "excluded_count": len(rows),
        "deleted_files": deleted_files,
        "catalogs_updated": catalogs_updated,
    }


def resolve_media_file_path(db_path: Path, cfg: OrganizerConfig, item_id: str) -> Path | None:
    """Resolve an existing media file path from export_dir, drive_mirror_dir, or source_path."""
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
    rel = _safe_rel_media_path(row["target_folder"], row["target_filename"])
    if rel is not None:
        for root in _active_export_dirs(cfg):
            candidate = root / rel
            if candidate.is_file():
                return candidate
    src = Path(str(row["source_path"] or ""))
    return src if src.is_file() else None
