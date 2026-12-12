"""Clustering and SQLite persistence helpers for PipelineOrchestrator."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from photo_organizer.ai_classifier import classify_with_agy
from photo_organizer.clustering import ClusterItem, cluster_and_stage_items, offline_reverse_geocode
from photo_organizer.config import IGNORED_SIDECAR_EXTENSIONS
from photo_organizer.db import SingleWriterQueue, open_connection, recompute_filenames
from photo_organizer.domain.taxonomy import is_generic_export_name
from photo_organizer.services.catalog_service import load_exported_folder_hints, snap_to_existing_folder
from photo_organizer.services.library_index import DEFAULT_BATCH_SIZE


@dataclass
class DiscoveredMedia:
    """Intermediate media item discovered during Stage 1 walk."""

    item_id: str
    path: Path
    ext: str
    size_bytes: int
    is_placeholder: bool
    sha256: str | None = None
    is_duplicate: bool = False
    already_in_dest: bool = False


@dataclass
class ProgressSnapshot:
    """Aggregate job progress emitted at most every 250ms (4 Hz)."""

    job_id: str
    status: str
    stage: str
    phase_label: str = "1/4 Depurando duplicados"
    total_files: int = 0
    processed_files: int = 0
    new_count: int = 0
    duplicates_count: int = 0
    screenshots_count: int = 0
    manual_review_count: int = 0
    placeholders_count: int = 0
    items_per_sec: float = 0.0
    batch_size: int = DEFAULT_BATCH_SIZE
    solo_primer_lote: bool = False
    batches: list[dict[str, Any]] = field(default_factory=list)
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "stage": self.stage,
            "phase_label": self.phase_label,
            "total_files": self.total_files,
            "processed_files": self.processed_files,
            "new_count": self.new_count,
            "duplicates_count": self.duplicates_count,
            "screenshots_count": self.screenshots_count,
            "manual_review_count": self.manual_review_count,
            "placeholders_count": self.placeholders_count,
            "items_per_sec": round(self.items_per_sec, 2),
            "batch_size": self.batch_size,
            "solo_primer_lote": self.solo_primer_lote,
            "batches": self.batches,
            "updated_at": self.updated_at,
        }


def persist_placeholder_entry(writer: SingleWriterQueue, entry: DiscoveredMedia, jid: str) -> None:
    """Enqueue placeholder media item row for manual review."""
    writer.enqueue(
        "INSERT OR REPLACE INTO media_items "
        "(id, job_id, source_path, ext, size_bytes, is_placeholder, target_folder, target_filename, route_reason) "
        "VALUES (?, ?, ?, ?, 0, 1, '_Revision_Manual', ?, 'onedrive_placeholder')",
        (entry.item_id, jid, str(entry.path), entry.ext, f"{entry.item_id}{entry.ext}"),
    )


def persist_already_in_dest_entry(
    writer: SingleWriterQueue,
    entry: DiscoveredMedia,
    jid: str,
    merged: dict[str, Any],
    sidecar_res: dict[str, Any],
    use_master_index: bool,
) -> None:
    """Enqueue skipped media item already present in destination library."""
    reason = "ya respaldado en índice maestro" if use_master_index else "already_in_library"
    writer.enqueue(
        "INSERT OR REPLACE INTO media_items (id, job_id, source_path, ext, size_bytes, sha256, is_duplicate, "
        "captured_at, latitude, longitude, sidecar_path, metadata_json, target_folder, target_filename, "
        "route_reason, export_state) "
        "VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, '_Omitidos_Ya_En_Biblioteca', ?, ?, 'PENDING_EXPORT')",
        (
            entry.item_id,
            jid,
            str(entry.path),
            entry.ext,
            entry.size_bytes,
            entry.sha256,
            merged.get("captured_at"),
            merged.get("latitude"),
            merged.get("longitude"),
            sidecar_res.get("sidecar_path"),
            json.dumps(merged),
            f"omitido_{entry.item_id}{entry.ext}",
            reason,
        ),
    )


def persist_staged_entry(
    writer: SingleWriterQueue,
    entry: DiscoveredMedia,
    jid: str,
    embedded: dict[str, Any],
    merged: dict[str, Any],
    sidecar_res: dict[str, Any],
) -> ClusterItem:
    """Enqueue staged media item and return ClusterItem for Stage 3."""
    writer.enqueue(
        "INSERT OR REPLACE INTO media_items (id, job_id, source_path, ext, size_bytes, sha256, is_duplicate, "
        "captured_at, latitude, longitude, sidecar_path, metadata_json, target_folder, target_filename, "
        "export_state) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '_Staging', ?, 'PENDING_EXPORT')",
        (
            entry.item_id,
            jid,
            str(entry.path),
            entry.ext,
            entry.size_bytes,
            entry.sha256,
            1 if entry.is_duplicate else 0,
            merged.get("captured_at"),
            merged.get("latitude"),
            merged.get("longitude"),
            sidecar_res.get("sidecar_path"),
            json.dumps(merged),
            f"pendiente_{entry.item_id}{entry.ext}",
        ),
    )
    return ClusterItem(
        id=entry.item_id,
        source_path=str(entry.path),
        ext=entry.ext,
        sha256=entry.sha256 or "",
        is_duplicate=entry.is_duplicate,
        captured_at=merged.get("captured_at"),
        latitude=merged.get("latitude"),
        longitude=merged.get("longitude"),
        route_reason="_Revision_Manual" if sidecar_res.get("route") == "_Revision_Manual" else None,
        has_camera_exif=bool(embedded.get("make") or embedded.get("model")),
        file_size=entry.size_bytes,
        duration_sec=embedded.get("duration_sec"),
    )


def walk_source_paths(src: Path) -> list[Path]:
    """Recursively collect non-sidecar media candidate paths under src."""
    raw_paths: list[Path] = []
    for root, _dirs, files in os.walk(src):
        root_p = Path(root)
        for fname in sorted(files):
            fpath = root_p / fname
            if fpath.suffix.lower() not in IGNORED_SIDECAR_EXTENSIONS and fpath.suffix.lower():
                raw_paths.append(fpath)
    return raw_paths


def build_batches_info(chunks: list[list[Any]]) -> list[dict[str, Any]]:
    """Build initial batch status metadata for progress snapshots."""
    return [
        {
            "batch_index": i + 1,
            "total_batches": len(chunks),
            "label": f"Lote {i + 1} de {len(chunks)}",
            "status": "pendiente",
            "total_items": len(c),
            "processed_items": 0,
            "duplicates_skipped": sum(1 for x in c if x.is_duplicate),
            "errors": 0,
            "elapsed_seconds": 0.0,
            "error_message": None,
        }
        for i, c in enumerate(chunks)
    ]


def mark_job_failed(db_path: Path, jid: str, exc: Exception) -> None:
    """Persist failed status and error message on the job row."""
    conn = open_connection(db_path)
    try:
        conn.execute(
            "UPDATE jobs SET status = 'failed', error_message = ?, updated_at = ? WHERE id = ?",
            (str(exc), datetime.now(timezone.utc).isoformat(), jid),
        )
        conn.commit()
    finally:
        conn.close()


def _rename_clusters_with_ai(
    cluster_inputs: list[ClusterItem],
    staged: dict[str, dict[str, Any]],
    *,
    antigravity_cli: str,
    ai_model: str,
) -> dict[str, str]:
    folder_items: dict[str, list[ClusterItem]] = {}
    for ci in cluster_inputs:
        tf = staged[ci.id]["target_folder"]
        rr = staged[ci.id].get("route_reason")
        if tf.startswith("01_Recuerdos/") and rr not in ("multiday_trip", "momentos_varios"):
            folder_items.setdefault(tf, []).append(ci)

    folder_renames: dict[str, str] = {}
    for old_folder, group_items in folder_items.items():
        parts = old_folder.split("/")
        if len(parts) < 3:
            continue
        year_part, ym_prefix = parts[1], parts[2].split(" - ")[0]
        first_item = group_items[0]
        loc = offline_reverse_geocode(first_item.latitude, first_item.longitude)
        gps_txt = f" | GPS: {loc}" if loc and not loc.startswith("GPS ") else ""
        parent_name = Path(first_item.source_path).parent.name
        carpeta_txt = "" if is_generic_export_name(parent_name) else f" | carpeta: {parent_name}"
        summary = f"{ym_prefix} | {len(group_items)} fotos{carpeta_txt}{gps_txt}"
        ai_name = classify_with_agy(summary, cli_command=antigravity_cli, model=ai_model)
        safe_ai = "".join("_" if c in '<>:"/\\|?*' else c for c in ai_name).strip()
        if safe_ai and not is_generic_export_name(safe_ai):
            folder_renames[old_folder] = f"01_Recuerdos/{year_part}/{ym_prefix} - {safe_ai}"
        elif loc and not loc.startswith("GPS ") and not is_generic_export_name(loc):
            folder_renames[old_folder] = f"01_Recuerdos/{year_part}/{ym_prefix} - {loc}"
    return folder_renames


def cluster_and_persist_items(
    *,
    db_path: Path,
    jid: str,
    cluster_inputs: list[ClusterItem],
    writer: SingleWriterQueue,
    time_gap_hours: float,
    gps_distance_km: float,
    antigravity_cli: str,
    ai_model: str,
    snapshot: Any,
) -> None:
    """Run clustering, optional AI folder naming, and persist target folders to SQLite."""
    from photo_organizer.adapters.geocoder import set_default_db_path

    set_default_db_path(db_path)
    staged = cluster_and_stage_items(
        cluster_inputs,
        time_gap_hours=time_gap_hours,
        gps_distance_km=gps_distance_km,
    )
    folder_renames = _rename_clusters_with_ai(
        cluster_inputs,
        staged,
        antigravity_cli=antigravity_cli,
        ai_model=ai_model,
    )
    conn_h = open_connection(db_path)
    try:
        jrow = conn_h.execute("SELECT dest_dir FROM jobs WHERE id = ?", (jid,)).fetchone()
        dest_p = Path(str(jrow["dest_dir"])) if jrow and jrow["dest_dir"] else Path(".")
    finally:
        conn_h.close()
    existing_hints = load_exported_folder_hints(db_path, dest_p)
    snapped_folders: set[str] = set()
    for ci in cluster_inputs:
        info = staged[ci.id]
        tf = folder_renames.get(info["target_folder"], info["target_folder"])
        snapped = snap_to_existing_folder(tf, info.get("location_label"), ci.captured_at, existing_hints)
        if snapped != tf:
            snapped_folders.add(snapped)
            tf = snapped
        info["target_folder"] = tf
        if tf.startswith("_Revision_Manual"):
            snapshot.manual_review_count += 1
        elif tf.startswith(("02_Capturas_y_Documentos", "03_Redes_y_Descargas")):
            snapshot.screenshots_count += 1
        if not ci.is_duplicate:
            snapshot.new_count += 1
        writer.enqueue(
            "UPDATE media_items SET target_folder = ?, target_filename = ?, "
            "location_label = ?, route_reason = ? WHERE id = ?",
            (tf, info["target_filename"], info["location_label"], info["route_reason"], ci.id),
        )
    writer.flush()
    touched_all = set(folder_renames.values()) | snapped_folders
    if touched_all:
        conn_rc = open_connection(db_path)
        try:
            with conn_rc:
                for new_tf in touched_all:
                    recompute_filenames(conn_rc, jid, new_tf)
        finally:
            conn_rc.close()
