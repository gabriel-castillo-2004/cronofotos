"""Portable tree plan export and import services."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from photo_organizer.db import open_connection, recompute_filenames

PORTABLE_PLAN_FILENAME = "_cronofotos_plan.json"


def save_portable_plan_atomic(plan_path: Path, plan_data: dict[str, Any]) -> Path:
    """Atomically write _cronofotos_plan.json via a .tmp file and os.replace."""
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = plan_path.parent / f"{plan_path.name}.tmp"
    payload = json.dumps(plan_data, ensure_ascii=False, indent=2)
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(str(tmp_path), str(plan_path))
    return plan_path


def _load_debate_rows(conn: Any, job_id: str) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    debate_rows = conn.execute(
        "SELECT folder, status, history_json FROM folder_debate_state WHERE job_id = ? ORDER BY folder ASC",
        (job_id,),
    ).fetchall()
    folders_state: dict[str, dict[str, Any]] = {}
    debate_history: list[dict[str, Any]] = []
    for dr in debate_rows:
        f_name = str(dr["folder"])
        st = str(dr["status"] or "pending")
        try:
            hist = json.loads(dr["history_json"] or "[]")
            if not isinstance(hist, list):
                hist = []
        except json.JSONDecodeError:
            hist = []
        folders_state[f_name] = {"status": st, "state": st, "history": hist}
        for entry in hist:
            if isinstance(entry, dict):
                debate_history.append({"folder": f_name, **entry})
    return folders_state, debate_history


def build_portable_plan(db_path: Path, job_id: str) -> dict[str, Any]:
    """Build the portable tree plan dictionary from SQLite without touching media files."""
    conn = open_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT sha256, target_folder, is_duplicate
            FROM media_items
            WHERE job_id = ? AND sha256 IS NOT NULL AND sha256 != ''
            ORDER BY is_duplicate ASC, target_folder ASC, target_filename ASC
            """,
            (job_id,),
        ).fetchall()
        files_map: dict[str, str] = {}
        all_folders: set[str] = set()
        for r in rows:
            sha, folder = str(r["sha256"]), str(r["target_folder"])
            all_folders.add(folder)
            files_map.setdefault(sha, folder)

        folders_state, debate_history = _load_debate_rows(conn, job_id)
        for f_name in sorted(all_folders):
            folders_state.setdefault(f_name, {"status": "pending", "state": "pending", "history": []})

        return {
            "version": 1,
            "job_id": job_id,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "files": files_map,
            "folders": folders_state,
            "debate_history": debate_history,
        }
    finally:
        conn.close()


def export_portable_plan(db_path: Path, job_id: str, dest_dir: Path) -> dict[str, Any]:
    """Export the full tree plan to dest_dir/_cronofotos_plan.json atomically."""
    plan_data = build_portable_plan(db_path, job_id)
    plan_path = dest_dir / PORTABLE_PLAN_FILENAME
    save_portable_plan_atomic(plan_path, plan_data)
    return {
        "job_id": job_id,
        "plan_path": str(plan_path),
        "file_count": len(plan_data["files"]),
        "folder_count": len(plan_data["folders"]),
        "plan": plan_data,
    }


def _pick_folder_key(obj: dict[str, Any]) -> str | None:
    for key in ("target_folder", "folder", "carpeta_destino", "dest_folder"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def extract_sha_folder_pairs(plan_data: dict[str, Any]) -> dict[str, str]:
    """Extract sha256 -> target_folder mapping from a portable plan dict."""
    mapping: dict[str, str] = {}
    files_obj = plan_data.get("files") or plan_data.get("sha256_map") or plan_data.get("items")
    if isinstance(files_obj, dict):
        for sha, val in files_obj.items():
            if isinstance(val, str) and val.strip():
                mapping[str(sha)] = val.strip()
            elif isinstance(val, dict) and (picked := _pick_folder_key(val)):
                mapping[str(sha)] = picked
    elif isinstance(files_obj, list):
        for item in files_obj:
            if isinstance(item, dict) and item.get("sha256") and (picked := _pick_folder_key(item)):
                mapping[str(item["sha256"])] = picked
    return mapping


def _sync_debate_folders(
    conn: Any,
    job_id: str,
    folders_obj: Any,
    history_by_folder: dict[str, list[dict[str, Any]]],
    now_iso: str,
) -> int:
    if not isinstance(folders_obj, dict):
        return 0
    synced = 0
    for folder_name, meta in folders_obj.items():
        if not isinstance(meta, dict):
            continue
        st = str(meta.get("status") or meta.get("state") or "pending").strip().lower()
        st = st if st in ("pending", "debated") else "pending"
        hist = meta.get("history")
        if not isinstance(hist, list):
            hist = history_by_folder.get(str(folder_name), [])
        conn.execute(
            """
            INSERT INTO folder_debate_state (job_id, folder, status, history_json, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(job_id, folder) DO UPDATE SET
                status = excluded.status,
                history_json = excluded.history_json,
                updated_at = excluded.updated_at
            """,
            (job_id, str(folder_name), st, json.dumps(hist, ensure_ascii=False), now_iso),
        )
        synced += 1
    return synced


def import_portable_plan(db_path: Path, job_id: str, plan_data: dict[str, Any]) -> dict[str, Any]:
    """Restore sha256->folder mappings, folder states, and debate history into SQLite."""
    sha_map = extract_sha_folder_pairs(plan_data)
    history_by_folder: dict[str, list[dict[str, Any]]] = {}
    if isinstance(plan_data.get("debate_history"), list):
        for entry in plan_data["debate_history"]:
            if isinstance(entry, dict) and entry.get("folder"):
                history_by_folder.setdefault(str(entry["folder"]), []).append(entry)

    updated_items = 0
    touched_folders: set[str] = set()
    conn = open_connection(db_path)
    try:
        with conn:
            for sha, target_folder in sha_map.items():
                old_rows = conn.execute(
                    "SELECT DISTINCT target_folder FROM media_items "
                    "WHERE job_id = ? AND sha256 = ? AND target_folder != ?",
                    (job_id, sha, target_folder),
                ).fetchall()
                cur = conn.execute(
                    "UPDATE media_items SET target_folder = ?, target_filename = '__plan_tmp_' || id "
                    "WHERE job_id = ? AND sha256 = ? AND target_folder != ?",
                    (target_folder, job_id, sha, target_folder),
                )
                if cur.rowcount > 0:
                    updated_items += cur.rowcount
                    touched_folders.add(target_folder)
                    touched_folders.update(str(r["target_folder"]) for r in old_rows)
            for folder in sorted(touched_folders):
                recompute_filenames(conn, job_id, folder)
            folders_synced = _sync_debate_folders(
                conn,
                job_id,
                plan_data.get("folders"),
                history_by_folder,
                datetime.now(timezone.utc).isoformat(),
            )
    finally:
        conn.close()
    return {"job_id": job_id, "updated_items": updated_items, "folders_synced": folders_synced}
