"""Idempotent crash-safe two-phase physical file exporter."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

from photo_organizer.config import IGNORED_SIDECAR_EXTENSIONS, to_win_long_path
from photo_organizer.db import open_connection
from photo_organizer.media import MediaMetadataService
from photo_organizer.services.catalog_service import generate_master_catalog
from photo_organizer.worker import (
    MASTER_INDEX_FILENAME,
    compute_sha256_streaming,
    load_index_file,
    load_library_index,
    save_index_file,
    save_library_index,
)

OMITTED_ROUTE_REASONS: frozenset[str] = frozenset({"already_in_library", "ya respaldado en índice maestro"})


def cleanup_orphaned_tmp_files(dest_dir: Path) -> int:
    """Remove any leftover .tmp files from an interrupted export."""
    if not dest_dir.exists():
        return 0
    removed = 0
    for candidate in dest_dir.rglob("*.tmp"):
        if candidate.is_file():
            try:
                candidate.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def _should_skip_row(row: Any, incremental_mode: bool, only_pending: bool = True) -> bool:
    return bool(
        row["export_state"] in ("VERIFIED", "EXPORTED", "EXCLUDED")
        or (only_pending and row["export_state"] != "PENDING_EXPORT")
        or row["route_reason"] in OMITTED_ROUTE_REASONS
        or (incremental_mode and bool(row["is_duplicate"]))
        or row["is_placeholder"]
        or str(row["ext"]).lower() in IGNORED_SIDECAR_EXTENSIONS
    )


def _mark_failed(conn: Any, row_id: str, batch_info: dict[str, Any], msg: str) -> None:
    conn.execute("UPDATE media_items SET export_state = 'FAILED' WHERE id = ?", (row_id,))
    conn.commit()
    batch_info["errors"] = int(batch_info["errors"]) + 1
    batch_info["error_message"] = msg
    batch_info["processed_items"] += 1


def _export_single_row(
    conn: Any,
    row: Any,
    dest_dir: Path,
    media_service: MediaMetadataService,
    lib_index: dict[str, dict[str, Any]],
    batch_info: dict[str, Any],
    *,
    incremental_mode: bool,
    crash_after: int | None,
    global_idx: int,
) -> tuple[str, int]:
    src = Path(row["source_path"])
    if not src.is_file():
        _mark_failed(conn, row["id"], batch_info, f"Archivo origen no encontrado: {src}")
        return "failed", 0

    eff_folder = str(row["target_folder"])
    if incremental_mode and eff_folder.startswith("01_Recuerdos/"):
        eff_folder = eff_folder[len("01_Recuerdos/") :]
    target_dir = dest_dir / eff_folder
    target_dir.mkdir(parents=True, exist_ok=True)
    final_path = target_dir / row["target_filename"]
    tmp_path = target_dir / f"{row['target_filename']}.tmp"

    shutil.copy2(to_win_long_path(src), to_win_long_path(tmp_path))
    expected_sha = row["sha256"] or compute_sha256_streaming(src)
    if compute_sha256_streaming(tmp_path) != expected_sha:
        tmp_path.unlink(missing_ok=True)
        _mark_failed(conn, row["id"], batch_info, f"SHA-256 no coincide para {src.name}")
        return "failed", 0

    conn.execute("UPDATE media_items SET export_state = 'COPIED' WHERE id = ?", (row["id"],))
    conn.commit()
    meta: dict[str, Any] = {}
    if row["metadata_json"]:
        try:
            meta = json.loads(row["metadata_json"])
        except json.JSONDecodeError:
            meta = {}
    media_service.embed_metadata(tmp_path, meta)
    conn.execute("UPDATE media_items SET export_state = 'METADATA_EMBEDDED' WHERE id = ?", (row["id"],))
    conn.commit()

    if crash_after is not None and global_idx == crash_after:
        raise RuntimeError("Simulated mid-export crash")

    os.replace(to_win_long_path(tmp_path), to_win_long_path(final_path))
    conn.execute("UPDATE media_items SET export_state = 'EXPORTED' WHERE id = ?", (row["id"],))
    conn.commit()

    file_size = final_path.stat().st_size if final_path.exists() else 0
    batch_info["processed_items"] += 1
    if row["is_duplicate"]:
        batch_info["duplicates_skipped"] += 1
    else:
        lib_index[expected_sha] = {"rel_path": f"{eff_folder}/{row['target_filename']}", "size_bytes": file_size}
    return "exported", file_size


def _save_export_indexes(
    db_path: Path,
    dest_dir: Path,
    lib_index: dict[str, dict[str, Any]],
    master_index_path: str | Path | None,
) -> None:
    try:
        save_library_index(dest_dir, lib_index)
    except OSError:
        pass
    try:
        master_path = db_path.parent / MASTER_INDEX_FILENAME
        master_index = load_index_file(master_path)
        if master_index_path and Path(str(master_index_path).strip()).is_file():
            master_index.update(load_index_file(Path(str(master_index_path).strip())))
        master_index.update(lib_index)
        save_index_file(master_path, master_index)
    except OSError:
        pass


def _export_chunk(
    conn: Any,
    chunk: list[Any],
    binfo: dict[str, Any],
    dest_dir: Path,
    media_service: MediaMetadataService,
    lib_index: dict[str, dict[str, Any]],
    stats: dict[str, int],
    *,
    global_idx: int,
    incremental_mode: bool,
    only_pending: bool,
    crash_after: int | None,
    pause_event: threading.Event | None,
) -> tuple[int, int]:
    t0, batch_exp = time.monotonic(), 0
    for row in chunk:
        global_idx += 1
        if pause_event is not None:
            pause_event.wait()
        if _should_skip_row(row, incremental_mode, only_pending=only_pending):
            stats["skipped"] += 1
            binfo["processed_items"] += 1
            continue
        outcome, fsz = _export_single_row(
            conn,
            row,
            dest_dir,
            media_service,
            lib_index,
            binfo,
            incremental_mode=incremental_mode,
            crash_after=crash_after,
            global_idx=global_idx,
        )
        if outcome == "failed":
            stats["failed"] += 1
        else:
            stats["exported"] += 1
            stats["bytes"] += fsz
            batch_exp += 1
            if row["sidecar_path"]:
                stats["sidecars"] += 1
            if row["is_duplicate"]:
                stats["duplicates"] += 1
    binfo["elapsed_seconds"] = round(time.monotonic() - t0, 3)
    return global_idx, batch_exp


def run_two_phase_export(
    db_path: Path,
    job_id: str,
    dest_dir: Path,
    media_service: MediaMetadataService,
    *,
    crash_after: int | None = None,
    batch_size: int = 100,
    solo_primer_lote: bool = False,
    incremental_mode: bool = False,
    only_pending: bool = True,
    master_index_path: str | Path | None = None,
    pause_event: threading.Event | None = None,
    on_batch_progress: Callable[[list[dict[str, Any]]], None] | None = None,
) -> dict[str, Any]:
    """Export staged media_items sequentially in batches without mutating source files."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    cleaned = cleanup_orphaned_tmp_files(dest_dir)
    lib_index = load_library_index(dest_dir)
    eff_batch = batch_size if batch_size and batch_size > 0 else 100
    conn = open_connection(db_path)
    stats = {"exported": 0, "bytes": 0, "duplicates": 0, "skipped": 0, "failed": 0, "sidecars": 0}
    batches_info: list[dict[str, Any]] = []

    try:
        rows = conn.execute(
            "SELECT id, source_path, ext, sha256, is_duplicate, is_placeholder, "
            "sidecar_path, target_folder, target_filename, metadata_json, export_state, route_reason "
            "FROM media_items WHERE job_id = ? ORDER BY target_folder ASC, target_filename ASC",
            (job_id,),
        ).fetchall()
        chunks = [rows[i : i + eff_batch] for i in range(0, len(rows), eff_batch)]
        batches_info = [
            {
                "batch_index": i + 1,
                "total_batches": len(chunks),
                "label": f"Lote {i + 1} de {len(chunks)}",
                "status": "pendiente",
                "total_items": len(c),
                "processed_items": 0,
                "duplicates_skipped": 0,
                "errors": 0,
                "elapsed_seconds": 0.0,
                "error_message": None,
            }
            for i, c in enumerate(chunks)
        ]
        global_idx = -1
        for b_idx, chunk in enumerate(chunks):
            binfo = batches_info[b_idx]
            if all(_should_skip_row(r, incremental_mode, only_pending=only_pending) for r in chunk):
                global_idx += len(chunk)
                binfo["status"], binfo["processed_items"] = "completado", len(chunk)
                stats["skipped"] += len(chunk)
                continue
            binfo["status"] = "en_proceso"
            if on_batch_progress:
                on_batch_progress(batches_info)
            global_idx, batch_exp = _export_chunk(
                conn,
                chunk,
                binfo,
                dest_dir,
                media_service,
                lib_index,
                stats,
                global_idx=global_idx,
                incremental_mode=incremental_mode,
                only_pending=only_pending,
                crash_after=crash_after,
                pause_event=pause_event,
            )
            binfo["status"] = "error" if (binfo["errors"] > 0 and batch_exp == 0) else "completado"
            if on_batch_progress:
                on_batch_progress(batches_info)
            if solo_primer_lote and b_idx == 0 and len(chunks) > 1:
                break
    finally:
        conn.close()
        _save_export_indexes(db_path, dest_dir, lib_index, master_index_path)
        catalog_info = generate_master_catalog(db_path, dest_dir, job_id=job_id)

    return {
        "exported": stats["exported"],
        "exported_bytes": stats["bytes"],
        "exported_gb": round(stats["bytes"] / (1024**3), 4),
        "duplicates": stats["duplicates"],
        "skipped": stats["skipped"],
        "failed": stats["failed"],
        "sidecars_merged": stats["sidecars"],
        "cleaned_tmp": cleaned,
        "batch_size": eff_batch,
        "solo_primer_lote": solo_primer_lote,
        "only_pending": only_pending,
        "catalog_md": catalog_info["md_path"],
        "catalog_json": catalog_info["json_path"],
        "batches": batches_info,
    }
