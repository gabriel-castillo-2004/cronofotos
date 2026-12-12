"""Export, portable plan, refine, and OS folder helpers for _LocalAppCore."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from photo_organizer.adapters.media_probe import MediaMetadataService
from photo_organizer.config import normalize_win_path
from photo_organizer.db import open_connection, recompute_filenames
from photo_organizer.services.export_plan import import_portable_plan
from photo_organizer.services.export_refine import refine_exported_tree
from photo_organizer.services.export_service import run_two_phase_export
from photo_organizer.services.smart_albums_service import ApiError
from photo_organizer.tree_ops import (
    merge_tree_folders,
    recluster_tree_from_db,
    rename_tree_folder,
    split_tree_folder,
)


def move_tree_item(db_path: Path, job_id: str, item_id: str, to_folder: str) -> dict[str, Any]:
    """Move a single item to to_folder and recompute deterministic filenames."""
    with open_connection(db_path) as conn:
        conn.execute(
            "UPDATE media_items SET target_folder = ? WHERE job_id = ? AND id = ?",
            (to_folder, job_id, item_id),
        )
        count = recompute_filenames(conn, job_id, to_folder)
    return {"item_id": item_id, "to_folder": to_folder, "updated": count}


def run_rename_folder(db_path: Path, job_id: str, old_folder: str, new_folder: str) -> dict[str, Any]:
    with open_connection(db_path) as conn:
        return rename_tree_folder(conn, job_id, old_folder, new_folder)


def run_merge_folders(db_path: Path, job_id: str, from_folder: str | list[str], to_folder: str) -> dict[str, Any]:
    sources = [from_folder] if isinstance(from_folder, str) else list(from_folder)
    with open_connection(db_path) as conn:
        return merge_tree_folders(conn, job_id, sources, to_folder)


def run_split_folder(
    db_path: Path, job_id: str, folder: str, *, mode: str = "day", gps_distance_km: float = 10.0
) -> dict[str, Any]:
    with open_connection(db_path) as conn:
        return split_tree_folder(conn, job_id, folder, mode=mode, gps_distance_km=gps_distance_km)


def run_recluster_tree(
    db_path: Path,
    job_id: str,
    *,
    time_gap_hours: float = 24.0,
    gps_distance_km: float = 25.0,
    separate_captures: bool = True,
    preserve_manual: bool = True,
) -> dict[str, Any]:
    with open_connection(db_path) as conn:
        return recluster_tree_from_db(
            conn,
            job_id,
            time_gap_hours=time_gap_hours,
            gps_distance_km=gps_distance_km,
            separate_captures=separate_captures,
            preserve_manual=preserve_manual,
        )


def open_os_folder(target_path: Path) -> None:
    """Open a local folder in the native OS file explorer."""
    if os.name == "nt":
        os.startfile(str(target_path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target_path)])
    else:
        subprocess.Popen(["xdg-open", str(target_path)])


def resolve_job_and_dest(db_path: Path, job_id: str | None) -> tuple[str, Path]:
    """Return (job_id, dest_dir) for the specified or latest job."""
    conn = open_connection(db_path)
    try:
        sql = (
            "SELECT id, dest_dir FROM jobs WHERE id = ?"
            if job_id
            else "SELECT id, dest_dir FROM jobs ORDER BY created_at DESC LIMIT 1"
        )
        row = conn.execute(sql, (job_id,) if job_id else ()).fetchone()
    finally:
        conn.close()
    if not row or not row["dest_dir"]:
        raise ApiError(404, "No hay trabajos con Carpeta Destino configurada")
    return str(row["id"]), Path(str(row["dest_dir"]))


def open_destination_dir(db_path: Path, job_id: str | None = None, path: str | None = None) -> dict[str, Any]:
    """Open destination directory by explicit path or job_id."""
    dest_str = (path or "").strip()
    if not dest_str and job_id:
        with open_connection(db_path) as conn:
            if row := conn.execute("SELECT dest_dir FROM jobs WHERE id = ?", (job_id,)).fetchone():
                dest_str = str(row["dest_dir"])
    if not dest_str:
        raise ApiError(400, "No destination directory specified")
    dest_path = Path(dest_str)
    if not dest_path.exists():
        raise ApiError(404, "Destination directory does not exist")
    open_os_folder(dest_path)
    return {"opened": True, "path": str(dest_path)}


def open_system_folder_restricted(
    db_path: Path,
    job_id: str | None = None,
    path: str | None = None,
) -> dict[str, Any]:
    """Open target folder only if it equals or is inside the configured dest_dir."""
    conn = open_connection(db_path)
    try:
        sql = (
            "SELECT dest_dir FROM jobs WHERE id = ?"
            if job_id
            else "SELECT dest_dir FROM jobs ORDER BY created_at DESC LIMIT 1"
        )
        row = conn.execute(sql, (job_id,) if job_id else ()).fetchone()
    finally:
        conn.close()
    if not row or not row["dest_dir"]:
        raise ApiError(404, "No hay Carpeta Destino configurada para este trabajo")
    allowed = normalize_win_path(str(row["dest_dir"]))
    target = normalize_win_path(path.strip()) if (path or "").strip() else allowed
    t_norm = Path(os.path.normcase(str(target)))
    a_norm = Path(os.path.normcase(str(allowed)))
    if t_norm != a_norm and a_norm not in t_norm.parents:
        raise ApiError(403, "Solo se permite abrir la Carpeta Destino configurada")
    if not target.exists():
        raise ApiError(404, "Destination directory does not exist")
    open_os_folder(target)
    return {"opened": True, "path": str(target)}


def execute_export_tree(
    db_path: Path,
    media_service: MediaMetadataService,
    state: dict[str, Any],
    job_id: str,
    *,
    batch_size: int = 100,
    solo_primer_lote: bool = False,
    incremental_mode: bool | None = None,
    only_pending: bool = True,
    master_index_path: str | None = None,
) -> dict[str, Any]:
    """Run two-phase export for a job."""
    conn = open_connection(db_path)
    try:
        job = conn.execute("SELECT id, dest_dir FROM jobs WHERE id = ?", (job_id,)).fetchone()
    finally:
        conn.close()
    if not job:
        raise ApiError(404, "Job not found")
    opts = state.get("job_options", {}).get(job_id, {})
    eff_inc = bool(incremental_mode) if incremental_mode is not None else bool(opts.get("incremental_mode", False))
    eff_master = (
        (master_index_path.strip() or None) if isinstance(master_index_path, str) else opts.get("master_index_path")
    )
    return run_two_phase_export(
        db_path,
        job_id,
        Path(job["dest_dir"]),
        media_service,
        batch_size=int(batch_size or 100),
        solo_primer_lote=bool(solo_primer_lote),
        incremental_mode=eff_inc,
        only_pending=bool(only_pending),
        master_index_path=eff_master,
    )


def import_tree_plan_file(
    db_path: Path,
    job_id: str | None = None,
    plan: dict[str, Any] | None = None,
    plan_path: str | None = None,
) -> dict[str, Any]:
    """Load and import a portable plan JSON into SQLite."""
    jid, dest_dir = resolve_job_and_dest(db_path, job_id)
    resolved = Path(plan_path) if plan_path else (dest_dir / "_cronofotos_plan.json")
    if plan is None:
        if not resolved.is_file():
            raise ApiError(404, f"No se encontró el archivo de plan: {resolved}")
        try:
            plan = json.loads(resolved.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ApiError(400, f"Plan JSON inválido: {exc}") from exc
    if not isinstance(plan, dict):
        raise ApiError(400, "El plan debe ser un objeto JSON válido")
    res = import_portable_plan(db_path, jid, plan)
    res["plan_path"] = str(resolved)
    return res


def refine_tree_dirs(
    db_path: Path,
    job_id: str | None = None,
    dest_dir: str | None = None,
    plan: dict[str, Any] | None = None,
    plan_path: str | None = None,
) -> dict[str, Any]:
    """Refine already-exported folders in place according to a plan."""
    r_jid = job_id
    r_dest = Path(dest_dir) if dest_dir and str(dest_dir).strip() else None
    if r_dest is None or r_jid is None:
        try:
            jid, db_dest = resolve_job_and_dest(db_path, r_jid)
            r_jid, r_dest = r_jid or jid, r_dest or db_dest
        except ApiError:
            if r_dest is None:
                raise
    try:
        return refine_exported_tree(db_path, r_dest, job_id=r_jid, plan_data=plan, plan_path=plan_path)
    except FileNotFoundError as exc:
        raise ApiError(404, str(exc)) from exc
    except (ValueError, json.JSONDecodeError) as exc:
        raise ApiError(400, str(exc)) from exc
