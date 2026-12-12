"""Health, settings, and OS folder dialog helpers for _LocalAppCore."""

from __future__ import annotations

import asyncio
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

from photo_organizer.adapters.ai_agy_client import DEFAULT_AGY_MODEL
from photo_organizer.adapters.ai_gemini_client import GeminiClassifier
from photo_organizer.adapters.exiftool_adapter import BinaryHealthCheck
from photo_organizer.adapters.media_probe import MediaMetadataService
from photo_organizer.config import (
    AGY_ALLOWED_NAMES,
    OrganizerConfig,
    is_standard_agy_binary,
    resolve_cli_binary,
    validate_source_dest_pair,
)
from photo_organizer.db import open_connection
from photo_organizer.services.smart_albums_service import ApiError


def ensure_bg_loop(core: Any) -> asyncio.AbstractEventLoop:
    """Start or return the background asyncio loop for stdlib HTTP mode."""
    with core._loop_lock:
        if core._loop is None or not core._loop.is_running():
            loop = asyncio.new_event_loop()
            ready = threading.Event()
            threading.Thread(
                target=lambda: (asyncio.set_event_loop(loop), ready.set(), loop.run_forever()), daemon=True
            ).start()
            ready.wait(timeout=5.0)
            core._loop = loop
        return core._loop


def get_settings_dict(cfg: OrganizerConfig, state: dict[str, Any]) -> dict[str, Any]:
    """Return current runtime settings dictionary."""
    return {
        "exiftool_path": cfg.exiftool_path or "",
        "ffmpeg_path": cfg.ffmpeg_path or "",
        "antigravity_cli": state["antigravity_cli"],
        "model": state["model"],
        "gemini_model": state["model"],
        "ai_configured": True,
    }


def build_health_status(cfg: OrganizerConfig, state: dict[str, Any]) -> dict[str, Any]:
    """Check exiftool, ffmpeg, and agy binary availability."""
    status = BinaryHealthCheck.check(cfg.exiftool_path, cfg.ffmpeg_path)
    agy_cmd = state.get("antigravity_cli") or "agy"
    agy_path = resolve_cli_binary(agy_cmd, allowed_names=AGY_ALLOWED_NAMES)
    model = state.get("model") or DEFAULT_AGY_MODEL
    return {
        "exiftool_available": status.exiftool_available,
        "exiftool_path": status.exiftool_path,
        "ffmpeg_available": status.ffmpeg_available,
        "ffmpeg_path": status.ffmpeg_path,
        "agy_ok": bool(agy_path),
        "ai_ok": bool(agy_path),
        "agy_path": agy_path,
        "antigravity_cli": agy_cmd,
        "ai_model": model,
        "model": model,
        "warnings": status.warnings,
    }


def apply_settings_update(core: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """Update runtime binary/model settings on _LocalAppCore."""
    if payload.get("exiftool_path") is not None:
        core.cfg.exiftool_path = str(payload["exiftool_path"]).strip() or None
    if payload.get("ffmpeg_path") is not None:
        core.cfg.ffmpeg_path = str(payload["ffmpeg_path"]).strip() or None
    cli_warning: str | None = None
    if (cli_cmd := payload.get("antigravity_cli")) is not None:
        cleaned = str(cli_cmd).strip() or "agy"
        if not is_standard_agy_binary(cleaned):
            cli_warning = (
                "El comando Antigravity CLI difiere del ejecutable estándar 'agy' "
                "(agy.exe/.cmd/.bat) y no se ejecutará."
            )
        core.state["antigravity_cli"] = cleaned
    if model := str(payload.get("model") or payload.get("gemini_model") or "").strip():
        core.state["model"] = model
    core.media_service.close()
    core.media_service = MediaMetadataService(core.cfg.exiftool_path, core.cfg.ffmpeg_path)
    core.thumbs.ffmpeg_bin = core.media_service.ffmpeg_bin
    core.orchestrator.media_service = core.media_service
    core.orchestrator.antigravity_cli = core.state["antigravity_cli"]
    core.orchestrator.ai_model = core.state["model"]
    settings = core.get_settings()
    if cli_warning:
        settings["warning"] = cli_warning
    return settings


def browse_folder_dialog(initial_dir: str | None = None) -> dict[str, Any]:
    """Open native folder picker dialog via tkinter or PowerShell fallback."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        sel = filedialog.askdirectory(initialdir=initial_dir or None, title="Seleccionar carpeta") or ""
        root.destroy()
        return {"path": sel, "cancelled": not bool(sel)}
    except Exception:
        pass
    if os.name == "nt" and (ps_bin := resolve_cli_binary("powershell")):
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "$d.Description = 'Seleccionar carpeta'; "
            "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.SelectedPath }"
        )
        try:
            proc = subprocess.run(
                [ps_bin, "-NoProfile", "-Command", script],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            sel = (proc.stdout or "").strip()
            return {"path": sel, "cancelled": not bool(sel)}
        except Exception as exc:
            return {"path": "", "cancelled": True, "error": str(exc)}
    return {"path": "", "cancelled": True}


def start_scan_job(
    core: Any,
    payload: dict[str, Any],
    loop: asyncio.AbstractEventLoop | None = None,
) -> dict[str, Any]:
    """Validate source/dest paths and launch background scan+stage job."""
    t_gap = float(payload.get("time_gap_hours", 4.0))
    g_dist = float(payload.get("gps_distance_km", 25.0))
    if t_gap <= 0 or g_dist <= 0:
        raise ApiError(400, "time_gap_hours and gps_distance_km must be positive.")
    try:
        src, dst = validate_source_dest_pair(
            str(payload.get("source_dir") or ""),
            str(payload.get("dest_dir") or ""),
        )
    except ValueError as exc:
        raise ApiError(400, str(exc)) from exc
    inc = bool(payload.get("incremental_mode") or payload.get("incremental") or False)
    mp = payload.get("master_index_path") or payload.get("previous_index_path")
    mp = mp.strip() or None if isinstance(mp, str) else mp

    async def _runner() -> None:
        jid = await core.orchestrator.run_job(
            src,
            dst,
            time_gap_hours=t_gap,
            gps_distance_km=g_dist,
            batch_size=int(payload.get("batch_size") or 100),
            solo_primer_lote=bool(payload.get("solo_primer_lote", False)),
            incremental_mode=inc,
            master_index_path=mp,
        )
        core.state["active_job_id"] = jid
        core.state.setdefault("job_options", {})[jid] = {"incremental_mode": inc, "master_index_path": mp}

    if loop is not None:
        core.state["job_task"] = loop.create_task(_runner())
    else:
        core.state["job_task"] = asyncio.run_coroutine_threadsafe(_runner(), core._ensure_bg_loop())
    return core.orchestrator.current_snapshot.to_dict()


def classify_items_batch(
    core: Any,
    item_ids: list[str],
    confirmed: bool,
    batch_size: int = 100,
    solo_primer_lote: bool = False,
) -> dict[str, Any]:
    """Run Gemini/agy batch classification for selected item_ids."""
    if confirmed:
        core._ai_cancel_event.clear()
    clf = GeminiClassifier(
        core.cfg.db_path,
        cli_command=core.state["antigravity_cli"],
        model=core.state["model"],
    )
    return clf.classify_batch(
        item_ids,
        confirmed=confirmed,
        batch_size=int(batch_size or 100),
        solo_primer_lote=bool(solo_primer_lote),
        cancel_event=core._ai_cancel_event,
    )


def create_custom_folder(db_path: Path, job_id: str, folder: str) -> dict[str, Any]:
    """Create a custom empty folder entry in SQLite."""
    clean = folder.strip().strip("/\\")
    if not clean or ".." in Path(clean).parts:
        raise ApiError(400, "Invalid folder name")
    with open_connection(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO custom_folders (job_id, folder, created_at) VALUES (?, ?, datetime('now'))",
            (job_id, clean),
        )
    return {"folder": clean, "created": True}


def fetch_item_thumbnail(core: Any, item_id: str) -> bytes:
    """Return JPEG thumbnail bytes for item_id."""
    conn = open_connection(core.cfg.db_path)
    try:
        row = conn.execute("SELECT id, source_path, sha256 FROM media_items WHERE id = ?", (item_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise ApiError(404, "Item not found")
    return core.thumbs.get_or_create(row["id"], Path(row["source_path"]), row["sha256"])
