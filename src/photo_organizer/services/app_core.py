"""Shared application controller coordinating services for FastAPI and stdlib HTTP."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

from photo_organizer.adapters.ai_agy_client import DEFAULT_AGY_MODEL
from photo_organizer.adapters.media_probe import MediaMetadataService
from photo_organizer.adapters.thumb_cache import ThumbnailCache
from photo_organizer.config import (
    OrganizerConfig,
)
from photo_organizer.db import init_db
from photo_organizer.services.ai_apply_service import apply_ai_tree_suggestions
from photo_organizer.services.ai_catalog_enricher import enrich_job_catalog_and_folders
from photo_organizer.services.ai_orchestration_service import (
    get_ai_tree_suggestions,
    regenerate_ai_names,
    run_ai_debate,
)
from photo_organizer.services.app_export_helpers import (
    execute_export_tree,
    import_tree_plan_file,
    move_tree_item,
    open_destination_dir,
    open_system_folder_restricted,
    refine_tree_dirs,
    resolve_job_and_dest,
    run_merge_folders,
    run_recluster_tree,
    run_rename_folder,
    run_split_folder,
)
from photo_organizer.services.app_settings_helpers import (
    apply_settings_update,
    browse_folder_dialog,
    build_health_status,
    classify_items_batch,
    create_custom_folder,
    ensure_bg_loop,
    fetch_item_thumbnail,
    get_settings_dict,
    start_scan_job,
)
from photo_organizer.services.export_plan import export_portable_plan
from photo_organizer.services.ingest_service import PipelineOrchestrator
from photo_organizer.services.people_faces_service import PeopleFacesService
from photo_organizer.services.places_triage_service import (
    add_custom_place,
    batch_classify_media,
    delete_custom_place,
    get_export_summary,
    list_custom_places,
)
from photo_organizer.services.smart_albums_service import (
    ApiError,
    create_smart_album,
    delete_smart_album,
    list_smart_albums,
    query_tree,
    update_smart_album,
)
from photo_organizer.services.tree_snapshots_service import (
    clean_generic_tree_names,
    create_tree_snapshot,
    list_tree_snapshots,
    restore_tree_snapshot,
)

_ApiError = ApiError


class _LocalAppCore:
    """Shared controller for FastAPI and stdlib HTTP server backends."""

    def __init__(self, cfg: OrganizerConfig) -> None:
        self.cfg = cfg
        init_db(cfg.db_path)
        from photo_organizer.adapters.geocoder import set_default_db_path

        set_default_db_path(cfg.db_path)
        self.media_service = MediaMetadataService(cfg.exiftool_path, cfg.ffmpeg_path)
        self.thumbs = ThumbnailCache(cfg.thumb_cache_dir, ffmpeg_bin=self.media_service.ffmpeg_bin)
        self.orchestrator = PipelineOrchestrator(
            cfg.db_path,
            self.media_service,
            max_workers=cfg.max_workers,
            antigravity_cli=cfg.antigravity_cli or "agy",
            ai_model=cfg.gemini_model or DEFAULT_AGY_MODEL,
        )
        self.people_faces = PeopleFacesService(cfg.db_path, cfg.data_dir, cfg.people_dir)
        self.state: dict[str, Any] = {
            "job_task": None,
            "active_job_id": None,
            "antigravity_cli": cfg.antigravity_cli or "agy",
            "model": cfg.gemini_model or DEFAULT_AGY_MODEL,
        }
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_lock = threading.Lock()
        self._ai_cancel_event = threading.Event()

    def _ensure_bg_loop(self) -> asyncio.AbstractEventLoop:
        return ensure_bg_loop(self)

    def health(self) -> dict[str, Any]:
        return build_health_status(self.cfg, self.state)

    def get_settings(self) -> dict[str, Any]:
        return get_settings_dict(self.cfg, self.state)

    def update_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        return apply_settings_update(self, payload)

    def browse_folder(self, initial_dir: str | None = None) -> dict[str, Any]:
        return browse_folder_dialog(initial_dir)

    def scan_start(self, payload: dict[str, Any], loop: asyncio.AbstractEventLoop | None = None) -> dict[str, Any]:
        return start_scan_job(self, payload, loop)

    def scan_pause(self) -> dict[str, Any]:
        self.orchestrator.pause()
        return self.orchestrator.current_snapshot.to_dict()

    def scan_resume(self) -> dict[str, Any]:
        self.orchestrator.resume()
        return self.orchestrator.current_snapshot.to_dict()

    def scan_status(self) -> dict[str, Any]:
        return self.orchestrator.current_snapshot.to_dict()

    def _active_jid(self, job_id: str | None = None) -> str | None:
        return job_id or self.state["active_job_id"] or self.orchestrator.current_snapshot.job_id

    def get_tree(
        self, job_id: str | None = None, folder: str | None = None, page: int = 1, page_size: int = 50,
        q: str | None = None, tags: str | None = None, date_from: str | None = None,
        date_to: str | None = None, orientation: str | None = None,
    ) -> dict[str, Any]:
        return query_tree(
            self.cfg.db_path, self._active_jid(job_id), folder=folder, page=page, page_size=page_size,
            q=q, tags=tags, date_from=date_from, date_to=date_to, orientation=orientation,
        )

    def list_smart_albums(self, job_id: str | None = None) -> dict[str, Any]:
        return list_smart_albums(self.cfg.db_path, self._active_jid(job_id))

    def create_smart_album(self, body: dict[str, Any], job_id: str | None = None) -> dict[str, Any]:
        return create_smart_album(self.cfg.db_path, body, self._active_jid(job_id or body.get("job_id")))

    def update_smart_album(self, album_id: str, body: dict[str, Any], job_id: str | None = None) -> dict[str, Any]:
        return update_smart_album(self.cfg.db_path, album_id, body, self._active_jid(job_id or body.get("job_id")))

    def delete_smart_album(self, album_id: str) -> dict[str, Any]:
        return delete_smart_album(self.cfg.db_path, album_id)

    def rename_folder(self, job_id: str, old_folder: str, new_folder: str) -> dict[str, Any]:
        return run_rename_folder(self.cfg.db_path, job_id, old_folder, new_folder)

    def merge_folders(self, job_id: str, from_folder: str | list[str], to_folder: str) -> dict[str, Any]:
        return run_merge_folders(self.cfg.db_path, job_id, from_folder, to_folder)

    def split_folder(
        self, job_id: str, folder: str, *, mode: str = "day", gps_distance_km: float = 10.0
    ) -> dict[str, Any]:
        return run_split_folder(self.cfg.db_path, job_id, folder, mode=mode, gps_distance_km=gps_distance_km)

    def recluster_tree(
        self, job_id: str, *, time_gap_hours: float = 24.0, gps_distance_km: float = 25.0,
        separate_captures: bool = True, preserve_manual: bool = True,
    ) -> dict[str, Any]:
        return run_recluster_tree(
            self.cfg.db_path, job_id, time_gap_hours=time_gap_hours, gps_distance_km=gps_distance_km,
            separate_captures=separate_captures, preserve_manual=preserve_manual,
        )

    def create_folder(self, job_id: str, folder: str) -> dict[str, Any]:
        return create_custom_folder(self.cfg.db_path, job_id, folder)

    def move_item(self, job_id: str, item_id: str, to_folder: str) -> dict[str, Any]:
        return move_tree_item(self.cfg.db_path, job_id, item_id, to_folder)

    def get_thumbnail(self, item_id: str) -> bytes:
        return fetch_item_thumbnail(self, item_id)

    def cancel_ai(self) -> dict[str, Any]:
        self._ai_cancel_event.set()
        return {"cancelled": True}

    def ai_classify(
        self, item_ids: list[str], confirmed: bool, batch_size: int = 100, solo_primer_lote: bool = False
    ) -> dict[str, Any]:
        return classify_items_batch(self, item_ids, confirmed, batch_size=batch_size, solo_primer_lote=solo_primer_lote)

    def list_people(self) -> dict[str, Any]:
        return self.people_faces.list_people()

    def add_person(self, label: str, filename: str, data: bytes) -> dict[str, Any]:
        return self.people_faces.add_person(label, filename, data)

    def delete_person(self, person_id: str) -> dict[str, Any]:
        return self.people_faces.delete_person(person_id)

    def get_person_image(self, person_id: str) -> tuple[bytes, str]:
        return self.people_faces.get_person_image(person_id)

    def get_face_discovery_status(self) -> dict[str, Any]:
        return self.people_faces.get_face_discovery_status()

    def start_face_discovery(self, job_id: str | None = None) -> dict[str, Any]:
        return self.people_faces.start_face_discovery(job_id, self.state.get("active_job_id"))

    def list_face_clusters(self, *, include_ignored: bool = False) -> dict[str, Any]:
        return self.people_faces.list_face_clusters(include_ignored=include_ignored)

    def update_face_cluster_entry(
        self, cluster_id: str, *, label: str | None = None, ignored: bool | None = None
    ) -> dict[str, Any]:
        return self.people_faces.update_face_cluster_entry(cluster_id, label=label, ignored=ignored)

    def get_face_cluster_image(self, cluster_id: str) -> tuple[bytes, str]:
        return self.people_faces.get_face_cluster_image(cluster_id)

    def regenerate_ai_names(self, job_id: str) -> dict[str, Any]:
        return regenerate_ai_names(
            self.cfg.db_path,
            self.thumbs,
            self.cfg.people_dir,
            self.people_faces.face_clusters_dir(),
            job_id,
            cli_cmd=self.state["antigravity_cli"],
            model=self.state["model"],
            cancel_event=self._ai_cancel_event,
        )

    def get_ai_tree_suggestions(self, job_id: str | None = None) -> dict[str, Any]:
        return get_ai_tree_suggestions(
            self.cfg.db_path,
            self.thumbs,
            self.cfg.people_dir,
            self.people_faces.face_clusters_dir(),
            self.cfg.data_dir,
            job_id,
            cli_cmd=self.state["antigravity_cli"],
            model=self.state["model"],
            cancel_event=self._ai_cancel_event,
        )

    def apply_ai_tree_suggestions(self, job_id: str, suggestions: list[dict[str, Any]]) -> dict[str, Any]:
        return apply_ai_tree_suggestions(self.cfg.db_path, job_id, suggestions)

    def run_ai_debate(self, job_id: str | None = None, *, resume: bool = False) -> dict[str, Any]:
        jid, dest_dir = self._resolve_job_and_dest(job_id)
        return run_ai_debate(
            self.cfg.db_path,
            self.thumbs,
            self.cfg.people_dir,
            self.people_faces.face_clusters_dir(),
            self.cfg.data_dir,
            jid,
            dest_dir,
            cli_cmd=self.state.get("antigravity_cli") or "agy",
            model=self.state.get("model") or DEFAULT_AGY_MODEL,
            resume=resume,
        )

    def open_destination(self, job_id: str | None = None, path: str | None = None) -> dict[str, Any]:
        return open_destination_dir(self.cfg.db_path, job_id, path)

    def open_system_folder(self, job_id: str | None = None, path: str | None = None) -> dict[str, Any]:
        return open_system_folder_restricted(self.cfg.db_path, job_id, path)

    def export_tree(
        self,
        job_id: str,
        batch_size: int = 100,
        solo_primer_lote: bool = False,
        incremental_mode: bool | None = None,
        master_index_path: str | None = None,
        only_pending: bool = True,
    ) -> dict[str, Any]:
        return execute_export_tree(
            self.cfg.db_path,
            self.media_service,
            self.state,
            job_id,
            batch_size=batch_size,
            solo_primer_lote=solo_primer_lote,
            incremental_mode=incremental_mode,
            only_pending=only_pending,
            master_index_path=master_index_path,
        )

    def _resolve_job_and_dest(self, job_id: str | None) -> tuple[str, Path]:
        return resolve_job_and_dest(self.cfg.db_path, job_id)

    def export_tree_plan(self, job_id: str | None = None) -> dict[str, Any]:
        jid, dest_dir = self._resolve_job_and_dest(job_id)
        return export_portable_plan(self.cfg.db_path, jid, dest_dir)

    def list_places(self) -> dict[str, Any]:
        return list_custom_places(self.cfg.db_path)

    def add_place(self, name: str, lat: float, lon: float, radius_km: float = 1.0) -> dict[str, Any]:
        return add_custom_place(self.cfg.db_path, name, lat, lon, radius_km)

    def delete_place(self, place_id: str) -> dict[str, Any]:
        return delete_custom_place(self.cfg.db_path, place_id)

    def batch_classify(self, job_id: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        return batch_classify_media(self.cfg.db_path, job_id, items)

    def export_summary(self, job_id: str | None = None) -> dict[str, Any]:
        return get_export_summary(self.cfg.db_path, self._active_jid(job_id))

    def clean_generic_names(self, job_id: str) -> dict[str, Any]:
        return clean_generic_tree_names(self.cfg.db_path, job_id)

    def list_snapshots(self, job_id: str | None = None) -> dict[str, Any]:
        return list_tree_snapshots(self.cfg.db_path, self._active_jid(job_id))

    def create_snapshot(self, job_id: str, name: str) -> dict[str, Any]:
        return create_tree_snapshot(self.cfg.db_path, job_id, name)

    def restore_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        return restore_tree_snapshot(self.cfg.db_path, snapshot_id)

    def enrich_catalog(self, job_id: str | None = None, *, preserve_manual: bool = True) -> dict[str, Any]:
        jid = self._active_jid(job_id)
        if not jid:
            raise ApiError(404, "No hay un trabajo activo para enriquecer")
        return enrich_job_catalog_and_folders(
            self.cfg.db_path, self.thumbs, jid,
            cli_cmd=self.state.get("antigravity_cli") or "agy",
            model=self.state.get("model") or DEFAULT_AGY_MODEL,
            people_dir=self.cfg.people_dir, preserve_manual=preserve_manual,
        )

    def import_tree_plan(
        self, job_id: str | None = None, plan: dict[str, Any] | None = None, plan_path: str | None = None,
    ) -> dict[str, Any]:
        return import_tree_plan_file(self.cfg.db_path, job_id, plan, plan_path)

    def refine_tree(
        self, job_id: str | None = None, dest_dir: str | None = None,
        plan: dict[str, Any] | None = None, plan_path: str | None = None,
    ) -> dict[str, Any]:
        return refine_tree_dirs(self.cfg.db_path, job_id, dest_dir, plan, plan_path)
