"""AI folder naming regeneration, tree suggestions, apply, and debate orchestration."""

from __future__ import annotations

import shutil
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from photo_organizer.adapters.ai_agy_client import DEFAULT_AGY_MODEL, classify_with_agy
from photo_organizer.adapters.ai_people_context import (
    load_whitelisted_face_clusters,
    resolve_folder_whitelisted_people,
)
from photo_organizer.adapters.geocoder import offline_reverse_geocode
from photo_organizer.config import AGY_ALLOWED_NAMES, VIDEO_EXTENSIONS, resolve_cli_binary
from photo_organizer.db import open_connection, recompute_filenames
from photo_organizer.domain.taxonomy import is_generic_export_name
from photo_organizer.services.ai_apply_service import safe_dt as _safe_dt
from photo_organizer.services.ai_debate_service import commit_debate_batch, debate_folder_batch_with_agy
from photo_organizer.services.ai_tree_optimizer import suggest_tree_optimizations
from photo_organizer.services.export_plan import export_portable_plan
from photo_organizer.services.smart_albums_service import ApiError
from photo_organizer.thumbnails import ThumbnailCache, extract_top_face_crops


def _stage_scene_and_faces(
    thumbs: ThumbnailCache, folder_items: list[Any], prefix: str
) -> tuple[str | None, list[Path]]:
    img_items = [it for it in folder_items if str(it["ext"]).lower() not in VIDEO_EXTENSIONS]
    if not img_items:
        return None, []
    tmp_dir = tempfile.mkdtemp(prefix=prefix)
    tmp_path = Path(tmp_dir)
    idxs = sorted({0, len(img_items) // 2, min(len(img_items) - 1, (len(img_items) * 3) // 4)})
    for idx in idxs:
        it = img_items[idx]
        tp = thumbs.get_or_create_resized(str(it["id"]), Path(str(it["source_path"])), sha256=it["sha256"], max_dim=320)
        if tp.is_file():
            (tmp_path / f"scene_{idx}.jpg").write_bytes(tp.read_bytes())
    extract_top_face_crops(
        [Path(str(it["source_path"])) for it in img_items[:12]], tmp_path, max_faces=4, file_prefix="face"
    )
    return tmp_dir, [tmp_path]


def regenerate_ai_names(
    db_path: Path,
    thumbs: ThumbnailCache,
    people_dir: Path,
    face_clusters_dir: Path,
    job_id: str,
    *,
    cli_cmd: str,
    model: str,
    cancel_event: threading.Event,
) -> dict[str, Any]:
    """Invalidate AI name cache and re-run AI folder naming on 01_Recuerdos/ folders."""
    cancel_event.clear()
    conn = open_connection(db_path)
    updated, total_folders, cancelled, last_error = 0, 0, False, None
    agy_available = bool(resolve_cli_binary(cli_cmd, allowed_names=AGY_ALLOWED_NAMES))
    try:
        with conn:
            conn.execute("DELETE FROM ai_cache")
        rows = conn.execute(
            "SELECT target_folder, COUNT(*) AS cnt, MIN(source_path) AS first_source_path, "
            "AVG(latitude) AS avg_lat, AVG(longitude) AS avg_lon "
            "FROM media_items WHERE job_id = ? AND target_folder LIKE '01_Recuerdos/%' GROUP BY target_folder",
            (job_id,),
        ).fetchall()
        total_folders = len(rows)
        has_fc, wl_fc = load_whitelisted_face_clusters(face_clusters_dir)
        with conn:
            for row in rows:
                if cancel_event.is_set():
                    cancelled = True
                    break
                old_folder = str(row["target_folder"])
                parts = old_folder.split("/")
                if len(parts) < 3:
                    continue
                year_part, ym_prefix = parts[1], parts[2].split(" - ")[0]
                loc = offline_reverse_geocode(row["avg_lat"], row["avg_lon"])
                gps_txt = f" | GPS: {loc}" if loc and not loc.startswith("GPS ") else ""
                parent_dir = Path(str(row["first_source_path"])).parent.name
                carpeta_txt = "" if is_generic_export_name(parent_dir) else f" | carpeta: {parent_dir}"
                summary = f"{ym_prefix} | {row['cnt']} fotos{carpeta_txt}{gps_txt}"
                f_items = conn.execute(
                    "SELECT id, source_path, ext, sha256 FROM media_items WHERE job_id = ? AND target_folder = ? "
                    "ORDER BY COALESCE(captured_at, '') ASC, COALESCE(sha256, '') ASC, source_path ASC",
                    (job_id, old_folder),
                ).fetchall()
                tmp_dir, add_dirs = _stage_scene_and_faces(thumbs, f_items, "agy_regen_")
                if has_fc and (people := resolve_folder_whitelisted_people([str(it["id"]) for it in f_items], wl_fc)):
                    summary = f"{summary} | Personas confirmadas: {', '.join(people)}"
                err_info: dict[str, str] = {}
                try:
                    ai_name = classify_with_agy(
                        summary,
                        cli_command=cli_cmd,
                        model=model,
                        cancel_event=cancel_event,
                        people_dir=None if has_fc else people_dir,
                        add_dirs=add_dirs,
                        error_out=err_info,
                    )
                finally:
                    if tmp_dir:
                        shutil.rmtree(tmp_dir, ignore_errors=True)
                last_error = err_info.get("reason") or last_error
                if cancel_event.is_set():
                    cancelled = True
                    break
                safe_ai = "".join("_" if c in '<>:"/\\|?*' else c for c in ai_name).strip()
                new_folder = f"01_Recuerdos/{year_part}/{ym_prefix} - {safe_ai}" if safe_ai else old_folder
                if new_folder != old_folder:
                    conn.execute(
                        "UPDATE media_items SET target_folder = ? WHERE job_id = ? AND target_folder = ?",
                        (new_folder, job_id, old_folder),
                    )
                    recompute_filenames(conn, job_id, new_folder)
                    updated += 1
    finally:
        conn.close()
    res: dict[str, Any] = {
        "job_id": job_id,
        "updated_folders": updated,
        "total_folders": total_folders,
        "cache_cleared": True,
        "cancelled": cancelled,
        "engine": f"agy · {model}" if agy_available else "Fallback local",
        "ai_engine": "agy" if agy_available else "heuristica_local",
        "model": model,
    }
    if last_error:
        res["error_reason"] = last_error
    return res


def _build_folder_summary(
    thumbs: ThumbnailCache, folder: str, items: list[Any], *, include_gap: bool = True
) -> tuple[dict[str, Any], str]:
    mid = len(items) // 2
    rep = next(
        (
            items[c]
            for off in range(len(items))
            if 0 <= (c := mid + (off if off % 2 == 0 else -off) // 2) < len(items)
            and str(items[c]["ext"]).lower() not in VIDEO_EXTENSIONS
        ),
        items[mid],
    )
    rep_id = str(rep["id"])
    thumb_path = thumbs.get_or_create_resized(rep_id, Path(str(rep["source_path"])), sha256=rep["sha256"], max_dim=256)
    img_items = [it for it in items if str(it["ext"]).lower() not in VIDEO_EXTENSIONS]
    sample_paths: list[str] = []
    if img_items:
        idxs = sorted(
            {
                0,
                len(img_items) // 4,
                len(img_items) // 2,
                min(len(img_items) - 1, (len(img_items) * 3) // 4),
                len(img_items) - 1,
            }
        )
        sample_paths = [
            str(
                thumbs.get_or_create_resized(
                    str(img_items[i]["id"]),
                    Path(str(img_items[i]["source_path"])),
                    sha256=img_items[i]["sha256"],
                    max_dim=320,
                )
            )
            for i in idxs
        ]
    dts = sorted(dt for it in items if it["captured_at"] and (dt := _safe_dt(str(it["captured_at"]))) is not None)
    max_gap = max(((dts[i] - dts[i - 1]).total_seconds() / 3600.0 for i in range(1, len(dts))), default=0.0)
    is_midnight = len(dts) >= 2 and dts[0].date() != dts[-1].date() and (dts[-1] - dts[0]).total_seconds() <= 14 * 3600
    loc = next((str(it["location_label"]) for it in items if it["location_label"]), None)
    summary: dict[str, Any] = {
        "folder": folder,
        "count": len(items),
        "media_ids": [str(it["id"]) for it in items],
        "start_date": dts[0].isoformat() if dts else None,
        "end_date": dts[-1].isoformat() if dts else None,
        "location_label": loc,
        "thumb_path": str(thumb_path),
        "thumb_paths": sample_paths or [str(thumb_path)],
    }
    if include_gap:
        summary["max_gap_hours"] = round(max_gap, 2)
        summary["is_midnight_merged"] = is_midnight
    return summary, rep_id


def get_ai_tree_suggestions(
    db_path: Path,
    thumbs: ThumbnailCache,
    people_dir: Path,
    face_clusters_dir: Path,
    data_dir: Path,
    job_id: str | None,
    *,
    cli_cmd: str,
    model: str,
    cancel_event: threading.Event,
) -> dict[str, Any]:
    """Build folder summaries + representative thumbnails and request AI suggestions."""
    cancel_event.clear()
    conn = open_connection(db_path)
    try:
        jid = job_id
        if not jid:
            row = conn.execute("SELECT id FROM jobs ORDER BY created_at DESC LIMIT 1").fetchone()
            if not row:
                raise ApiError(404, "No hay trabajos activos para analizar")
            jid = str(row["id"])
        rows = conn.execute(
            "SELECT id, source_path, ext, sha256, captured_at, location_label, target_folder "
            "FROM media_items WHERE job_id = ? AND target_folder LIKE '01_Recuerdos/%' "
            "ORDER BY target_folder ASC, COALESCE(captured_at, '') ASC, COALESCE(sha256, '') ASC, source_path ASC",
            (jid,),
        ).fetchall()
    finally:
        conn.close()

    by_folder: dict[str, list[Any]] = {}
    for r in rows:
        by_folder.setdefault(str(r["target_folder"]), []).append(r)

    summaries, rep_map = [], {}
    for folder, items in by_folder.items():
        summary, rep_id = _build_folder_summary(thumbs, folder, items)
        summaries.append(summary)
        rep_map[folder] = rep_id

    res = suggest_tree_optimizations(
        summaries,
        cli_command=cli_cmd,
        model=model,
        timeout=60.0,
        cancel_event=cancel_event,
        people_dir=people_dir,
        face_clusters_dir=face_clusters_dir,
        data_dir=data_dir,
    )
    enriched = []
    for s in res["suggestions"]:
        item = dict(s)
        before = item.get("before")
        rid = rep_map.get(str((before[0] if isinstance(before, list) and before else before) or ""))
        if rid:
            item["thumb_item_id"], item["thumb_url"] = rid, f"/api/thumbnails/{rid}"
        enriched.append(item)
    out: dict[str, Any] = {"job_id": jid, "engine": res["engine"], "suggestions": enriched}
    if res.get("error_reason"):
        out["error_reason"] = res["error_reason"]
    return out


def run_ai_debate(
    db_path: Path,
    thumbs: ThumbnailCache,
    people_dir: Path,
    face_clusters_dir: Path,
    data_dir: Path,
    jid: str,
    dest_dir: Path,
    *,
    cli_cmd: str,
    model: str = DEFAULT_AGY_MODEL,
    resume: bool = False,
) -> dict[str, Any]:
    """Run resumable 2-agent consensus debate (Curador + Auditor) in batches of 5 folders."""
    conn = open_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT id, source_path, ext, sha256, captured_at, location_label, target_folder "
            "FROM media_items WHERE job_id = ? AND target_folder LIKE '01_Recuerdos/%' "
            "ORDER BY target_folder ASC, COALESCE(captured_at, '') ASC, COALESCE(sha256, '') ASC, source_path ASC",
            (jid,),
        ).fetchall()
        by_folder: dict[str, list[Any]] = {}
        for r in rows:
            by_folder.setdefault(str(r["target_folder"]), []).append(r)
        all_folders = list(by_folder.keys())
        now_iso = datetime.now(timezone.utc).isoformat()
        with conn:
            sql = (
                "INSERT INTO folder_debate_state (job_id, folder, status, history_json, updated_at) "
                "VALUES (?, ?, 'pending', '[]', ?) "
                "ON CONFLICT(job_id, folder) DO UPDATE SET "
                "status = 'pending', history_json = '[]', updated_at = excluded.updated_at"
                if not resume
                else "INSERT OR IGNORE INTO folder_debate_state "
                "(job_id, folder, status, history_json, updated_at) VALUES (?, ?, 'pending', '[]', ?)"
            )
            for f in all_folders:
                conn.execute(sql, (jid, f, now_iso))
        status_map = {
            str(sr["folder"]): str(sr["status"])
            for sr in conn.execute("SELECT folder, status FROM folder_debate_state WHERE job_id = ?", (jid,)).fetchall()
        }
    finally:
        conn.close()

    pending = [f for f in all_folders if status_map.get(f, "pending") != "debated"]
    total_cnt, debated_cnt = len(all_folders), len(all_folders) - len(pending)
    for i in range(0, len(pending), 5):
        summaries = [_build_folder_summary(thumbs, f, by_folder[f], include_gap=False)[0] for f in pending[i : i + 5]]
        res = debate_folder_batch_with_agy(
            summaries,
            cli_command=cli_cmd,
            model=model,
            timeout=60.0,
            people_dir=people_dir,
            face_clusters_dir=face_clusters_dir,
            data_dir=data_dir,
        )
        if not res.get("ok"):
            export_portable_plan(db_path, jid, dest_dir)
            return {
                "job_id": jid,
                "status": "paused",
                "paused": True,
                "pause_reason": str(res.get("error_reason") or "Error de cuota o autenticación en agy"),
                "completed_folders": debated_cnt,
                "total_folders": total_cnt,
                "pending_folders": total_cnt - debated_cnt,
                "progress_label": f"{debated_cnt}/{total_cnt} carpetas listas",
                "can_resume": True,
                "engine": f"agy · {model}",
            }
        debated_cnt += commit_debate_batch(db_path, jid, res.get("decisions", []))
        export_portable_plan(db_path, jid, dest_dir)

    plan_res = export_portable_plan(db_path, jid, dest_dir)
    return {
        "job_id": jid,
        "status": "completed",
        "paused": False,
        "completed_folders": total_cnt,
        "total_folders": total_cnt,
        "pending_folders": 0,
        "progress_label": f"{total_cnt}/{total_cnt} carpetas listas",
        "can_resume": False,
        "plan_path": plan_res["plan_path"],
        "engine": f"agy · {model}",
    }
