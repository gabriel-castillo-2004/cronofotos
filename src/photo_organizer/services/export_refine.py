"""In-place relocation of exported files according to _cronofotos_plan.json."""

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from photo_organizer.config import to_win_long_path
from photo_organizer.db import open_connection
from photo_organizer.services.export_plan import (
    PORTABLE_PLAN_FILENAME,
    build_portable_plan,
    extract_sha_folder_pairs,
    import_portable_plan,
    save_portable_plan_atomic,
)
from photo_organizer.worker import (
    INDEX_FILENAME,
    MASTER_INDEX_FILENAME,
    MASTER_PLAN_FILENAME,
    compute_sha256_streaming,
    load_index_file,
    load_library_index,
    save_index_file,
    save_library_index,
)


def _next_available_path(target_dir: Path, filename: str, reserved: set[Path]) -> Path:
    candidate = target_dir / filename
    if candidate not in reserved and not candidate.exists():
        reserved.add(candidate)
        return candidate
    stem, ext = Path(filename).stem, Path(filename).suffix
    match = re.match(r"^(.*)_(\d{3})$", stem)
    base_stem = match.group(1) if match else stem
    counter = int(match.group(2)) if match else 0
    while True:
        counter += 1
        alt = target_dir / f"{base_stem}_{counter:03d}{ext}"
        if alt not in reserved and not alt.exists():
            reserved.add(alt)
            return alt


def _safe_move_win(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(to_win_long_path(src), to_win_long_path(dst))
    except OSError:
        shutil.move(to_win_long_path(src), to_win_long_path(dst))


def _remove_empty_dirs(root_dir: Path) -> int:
    if not root_dir.exists():
        return 0
    removed = 0
    for dirpath, _dirnames, _filenames in os.walk(root_dir, topdown=False):
        p = Path(dirpath)
        if p == root_dir:
            continue
        try:
            if not any(p.iterdir()):
                p.rmdir()
                removed += 1
        except OSError:
            pass
    return removed


def _scan_dest_disk(dest_dir: Path) -> dict[str, Path]:
    disk_by_sha: dict[str, Path] = {}
    tracked: set[Path] = set()
    for sha, info in load_library_index(dest_dir).items():
        if isinstance(info, dict) and info.get("rel_path"):
            cand = dest_dir / str(info["rel_path"])
            if cand.is_file():
                disk_by_sha[str(sha)] = cand
                tracked.add(cand.resolve())
    ignored_names = {INDEX_FILENAME, f"{INDEX_FILENAME}.tmp", PORTABLE_PLAN_FILENAME, f"{PORTABLE_PLAN_FILENAME}.tmp"}
    for existing in sorted(dest_dir.rglob("*")):
        if (
            not existing.is_file()
            or existing.name in ignored_names
            or existing.suffix == ".tmp"
            or "_Duplicados" in existing.parts
            or existing.resolve() in tracked
        ):
            continue
        disk_by_sha[compute_sha256_streaming(existing)] = existing
        tracked.add(existing.resolve())
    return disk_by_sha


def _load_desired_by_sha(
    db_path: Path, job_id: str | None, plan_data: dict[str, Any], disk_by_sha: dict[str, Path]
) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    desired: dict[str, tuple[str, str]] = {}
    if job_id:
        import_portable_plan(db_path, job_id, plan_data)
        conn = open_connection(db_path)
        try:
            rows = conn.execute(
                "SELECT sha256, target_folder, target_filename FROM media_items "
                "WHERE job_id = ? AND is_duplicate = 0 AND is_placeholder = 0 "
                "AND sha256 IS NOT NULL AND sha256 != '' ORDER BY target_folder ASC, target_filename ASC",
                (job_id,),
            ).fetchall()
            for r in rows:
                desired.setdefault(str(r["sha256"]), (str(r["target_folder"]), str(r["target_filename"])))
        finally:
            conn.close()
    plan_sha_map = extract_sha_folder_pairs(plan_data)
    for sha, folder in plan_sha_map.items():
        if sha not in desired and sha in disk_by_sha:
            desired[sha] = (folder, disk_by_sha[sha].name)
    return desired, plan_sha_map


def _apply_refine_moves(
    dest_dir: Path,
    disk_by_sha: dict[str, Path],
    desired_by_sha: dict[str, tuple[str, str]],
) -> tuple[int, list[tuple[str, str]]]:
    pending_moves: list[tuple[str, Path, Path, str]] = []
    reserved: set[Path] = set()
    for sha, cur in disk_by_sha.items():
        if sha not in desired_by_sha:
            reserved.add(cur)
            continue
        tf, fn = desired_by_sha[sha]
        if cur.relative_to(dest_dir).as_posix() == f"{tf}/{fn}":
            reserved.add(cur)
        else:
            pending_moves.append((sha, cur, dest_dir / tf, fn))

    staged_temps = []
    for sha, cur, tdir, fn in pending_moves:
        tmp = cur.parent / f"._refine_{uuid.uuid4().hex[:8]}_{cur.name}.tmp"
        _safe_move_win(cur, tmp)
        staged_temps.append((sha, tmp, tdir, fn))

    moved_count = 0
    fn_updates: list[tuple[str, str]] = []
    for sha, tmp, tdir, fn in staged_temps:
        tdir.mkdir(parents=True, exist_ok=True)
        final_p = _next_available_path(tdir, fn, reserved)
        _safe_move_win(tmp, final_p)
        disk_by_sha[sha] = final_p
        moved_count += 1
        if final_p.name != fn:
            fn_updates.append((final_p.name, sha))
    return moved_count, fn_updates


def refine_exported_tree(
    db_path: Path,
    dest_dir: Path,
    *,
    job_id: str | None = None,
    plan_data: dict[str, Any] | None = None,
    plan_path: str | Path | None = None,
) -> dict[str, Any]:
    """Relocate already-exported files in-place within dest_dir according to _cronofotos_plan.json."""
    if not dest_dir.is_dir():
        raise FileNotFoundError(f"La Carpeta Destino no existe: {dest_dir}")
    resolved_plan_path = Path(plan_path) if plan_path else (dest_dir / PORTABLE_PLAN_FILENAME)
    if plan_data is None:
        if not resolved_plan_path.is_file():
            raise FileNotFoundError(f"No se encontró el plan: {resolved_plan_path}")
        plan_data = json.loads(resolved_plan_path.read_text(encoding="utf-8"))
    if not isinstance(plan_data, dict):
        raise ValueError("El plan debe ser un objeto JSON válido")

    disk_by_sha = _scan_dest_disk(dest_dir)
    desired_by_sha, plan_sha_map = _load_desired_by_sha(db_path, job_id, plan_data, disk_by_sha)
    moved_count, fn_updates = _apply_refine_moves(dest_dir, disk_by_sha, desired_by_sha)

    if job_id and fn_updates:
        conn = open_connection(db_path)
        try:
            with conn:
                conn.executemany(
                    "UPDATE media_items SET target_filename = ? WHERE job_id = ? AND sha256 = ?",
                    [(n, job_id, s) for n, s in fn_updates],
                )
        finally:
            conn.close()

    removed_dirs = _remove_empty_dirs(dest_dir)
    now_iso = datetime.now(timezone.utc).isoformat()
    new_index = {
        sha: {"rel_path": p.relative_to(dest_dir).as_posix(), "size_bytes": p.stat().st_size, "indexed_at": now_iso}
        for sha, p in sorted(disk_by_sha.items())
        if p.is_file()
    }
    save_library_index(dest_dir, new_index)
    master_idx_path = db_path.parent / MASTER_INDEX_FILENAME
    master_idx = load_index_file(master_idx_path)
    master_idx.update(new_index)
    save_index_file(master_idx_path, master_idx)

    updated_plan = (
        build_portable_plan(db_path, job_id)
        if job_id
        else {
            "version": int(plan_data.get("version") or 1),
            "updated_at": now_iso,
            "files": dict(plan_sha_map),
            "folders": plan_data.get("folders") if isinstance(plan_data.get("folders"), dict) else {},
            "debate_history": plan_data.get("debate_history")
            if isinstance(plan_data.get("debate_history"), list)
            else [],
        }
    )
    for sha, folder in plan_sha_map.items():
        updated_plan["files"].setdefault(sha, folder)
    dest_plan_path = save_portable_plan_atomic(dest_dir / PORTABLE_PLAN_FILENAME, updated_plan)

    master_plan_path = db_path.parent / MASTER_PLAN_FILENAME
    existing_mp: dict[str, Any] = {}
    if master_plan_path.is_file():
        try:
            existing_mp = json.loads(master_plan_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing_mp = {}
    merged_files = dict(existing_mp.get("files") or {})
    merged_files.update(updated_plan.get("files", {}))
    save_portable_plan_atomic(
        master_plan_path,
        {
            "version": int(existing_mp.get("version") or 1),
            "updated_at": now_iso,
            "files": merged_files,
            "folders": updated_plan.get("folders", {}),
        },
    )
    return {
        "refined": True,
        "moved": moved_count,
        "total_files": len(new_index),
        "removed_empty_dirs": removed_dirs,
        "index_path": str(dest_dir / INDEX_FILENAME),
        "plan_path": str(dest_plan_path),
        "master_plan_path": str(master_plan_path),
    }
