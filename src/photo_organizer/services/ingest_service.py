"""Resumable async pipeline orchestrator with pause/resume and 4 Hz progress snapshots."""

from __future__ import annotations

import asyncio
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from photo_organizer.ai_classifier import DEFAULT_AGY_MODEL
from photo_organizer.clustering import ClusterItem
from photo_organizer.config import is_onedrive_placeholder, validate_source_dest_pair
from photo_organizer.db import SingleWriterQueue, init_db
from photo_organizer.media import MediaMetadataService
from photo_organizer.services.ingest_persistence import (
    DiscoveredMedia as _DiscoveredMedia,
)
from photo_organizer.services.ingest_persistence import (
    ProgressSnapshot,
    build_batches_info,
    cluster_and_persist_items,
    mark_job_failed,
    persist_already_in_dest_entry,
    persist_placeholder_entry,
    persist_staged_entry,
    walk_source_paths,
)
from photo_organizer.services.library_index import (
    DEFAULT_BATCH_SIZE,
    compute_sha256_streaming,
    load_library_index,
    load_master_index,
    normalize_batch_size,
)
from photo_organizer.sidecar import build_json_index, merge_metadata, resolve_sidecar


class PipelineOrchestrator:
    """Runs Stage 1 (walk+SHA256), Stage 2 (Takeout+EXIF), and Stage 3 (cluster+stage)."""

    def __init__(
        self,
        db_path: Path,
        media_service: MediaMetadataService,
        max_workers: int = 4,
        on_progress: Callable[[ProgressSnapshot], None] | None = None,
        antigravity_cli: str = "agy",
        ai_model: str = DEFAULT_AGY_MODEL,
    ) -> None:
        self.db_path = db_path
        self.media_service = media_service
        self.max_workers = max_workers
        self.on_progress = on_progress
        self.antigravity_cli = antigravity_cli
        self.ai_model = ai_model
        self._pause_event = asyncio.Event()
        self._pause_event.set()
        self._last_emit_ts = 0.0
        self._current_snapshot = ProgressSnapshot(job_id="", status="idle", stage="init")
        init_db(self.db_path)

    @property
    def current_snapshot(self) -> ProgressSnapshot:
        return self._current_snapshot

    def pause(self) -> None:
        self._pause_event.clear()
        self._current_snapshot.status = "paused"
        self._emit(force=True)

    def resume(self) -> None:
        self._pause_event.set()
        if self._current_snapshot.status == "paused":
            self._current_snapshot.status = "scanning"
            self._emit(force=True)

    def _emit(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_emit_ts) < 0.25:
            return
        self._last_emit_ts = now
        self._current_snapshot.updated_at = datetime.now(timezone.utc).isoformat()
        if self.on_progress:
            self.on_progress(self._current_snapshot)

    def _walk_source_paths(self, src: Path) -> list[Path]:
        return walk_source_paths(src)

    def _discover_entries(
        self, raw_paths: list[Path], start_ts: float
    ) -> tuple[list[_DiscoveredMedia], dict[int, list[_DiscoveredMedia]]]:
        discovered: list[_DiscoveredMedia] = []
        size_groups: dict[int, list[_DiscoveredMedia]] = {}
        total_raw = len(raw_paths)
        worker_mod = sys.modules.get("photo_organizer.worker")
        placeholder_fn = getattr(worker_mod, "is_onedrive_placeholder", is_onedrive_placeholder)
        for idx, fpath in enumerate(raw_paths, start=1):
            item_id, ext = uuid.uuid4().hex, fpath.suffix.lower()
            if placeholder_fn(fpath):
                self._current_snapshot.placeholders_count += 1
                discovered.append(
                    _DiscoveredMedia(item_id=item_id, path=fpath, ext=ext, size_bytes=0, is_placeholder=True)
                )
            else:
                sz = fpath.stat().st_size
                entry = _DiscoveredMedia(item_id=item_id, path=fpath, ext=ext, size_bytes=sz, is_placeholder=False)
                discovered.append(entry)
                size_groups.setdefault(sz, []).append(entry)
            if idx % 25 == 0 or idx == total_raw:
                self._current_snapshot.processed_files = idx
                self._current_snapshot.items_per_sec = idx / max(0.001, time.monotonic() - start_ts)
                self._emit(force=True)
        return discovered, size_groups

    async def _dedup_hashes(
        self,
        pool: ThreadPoolExecutor,
        size_groups: dict[int, list[_DiscoveredMedia]],
        dest_index: dict[str, dict[str, Any]],
    ) -> int:
        loop = asyncio.get_running_loop()
        existing_hashes = set(dest_index.keys())
        existing_sizes = {
            int(v.get("size_bytes", -1))
            for v in dest_index.values()
            if isinstance(v, dict) and v.get("size_bytes") is not None
        }
        has_unknown = any(not isinstance(v, dict) or v.get("size_bytes") is None for v in dest_index.values())
        seen: set[str] = set()
        dups = 0
        for sz, group in size_groups.items():
            if len(group) <= 1 and sz not in existing_sizes and not has_unknown:
                continue
            for entry in group:
                await self._pause_event.wait()
                sha = await loop.run_in_executor(pool, compute_sha256_streaming, entry.path)
                entry.sha256 = sha
                if sha in existing_hashes:
                    entry.already_in_dest, entry.is_duplicate = True, True
                    dups += 1
                elif sha in seen:
                    entry.is_duplicate = True
                    dups += 1
                else:
                    seen.add(sha)
        return dups

    async def _process_one_entry(
        self,
        entry: _DiscoveredMedia,
        jid: str,
        writer: SingleWriterQueue,
        pool: ThreadPoolExecutor,
        dir_json_cache: dict[Path, dict[str, Path]],
        use_master_index: bool,
    ) -> ClusterItem | None:
        if entry.is_placeholder:
            persist_placeholder_entry(writer, entry, jid)
            self._current_snapshot.manual_review_count += 1
            return None

        parent = entry.path.parent
        if parent not in dir_json_cache:
            dir_json_cache[parent] = build_json_index(parent)
        sidecar_res = resolve_sidecar(entry.path, dir_json_cache[parent])
        embedded = await asyncio.get_running_loop().run_in_executor(pool, self.media_service.read_metadata, entry.path)
        merged = merge_metadata(embedded, sidecar_res.get("metadata", {}))

        if entry.already_in_dest:
            persist_already_in_dest_entry(writer, entry, jid, merged, sidecar_res, use_master_index)
            return None

        return persist_staged_entry(writer, entry, jid, embedded, merged, sidecar_res)

    def _cluster_and_persist(
        self,
        jid: str,
        cluster_inputs: list[ClusterItem],
        writer: SingleWriterQueue,
        time_gap_hours: float,
        gps_distance_km: float,
    ) -> None:
        self._current_snapshot.stage = "clustering"
        self._current_snapshot.phase_label = "3/4 Nombrando carpetas con IA"
        self._emit(force=True)
        cluster_and_persist_items(
            db_path=self.db_path,
            jid=jid,
            cluster_inputs=cluster_inputs,
            writer=writer,
            time_gap_hours=time_gap_hours,
            gps_distance_km=gps_distance_km,
            antigravity_cli=self.antigravity_cli,
            ai_model=self.ai_model,
            snapshot=self._current_snapshot,
        )

    async def run_job(
        self,
        source_dir: Path,
        dest_dir: Path,
        *,
        job_id: str | None = None,
        time_gap_hours: float = 4.0,
        gps_distance_km: float = 25.0,
        batch_size: int = DEFAULT_BATCH_SIZE,
        solo_primer_lote: bool = False,
        incremental_mode: bool = False,
        master_index_path: str | Path | None = None,
    ) -> str:
        """Execute or resume a scan+stage job with global size+SHA-256 dedup and batching."""
        src, dst = validate_source_dest_pair(source_dir, dest_dir)
        jid = job_id or uuid.uuid4().hex
        eff_batch = normalize_batch_size(batch_size)
        now, start_ts = datetime.now(timezone.utc).isoformat(), time.monotonic()

        self._current_snapshot = ProgressSnapshot(
            job_id=jid,
            status="scanning",
            stage="discovery",
            batch_size=eff_batch,
            solo_primer_lote=solo_primer_lote,
        )
        self._emit(force=True)
        writer = SingleWriterQueue(self.db_path, batch_size=80)
        writer.enqueue(
            "INSERT OR REPLACE INTO jobs (id, source_dir, dest_dir, status, stage, created_at, updated_at) "
            "VALUES (?, ?, ?, 'scanning', 'discovery', ?, ?)",
            (jid, str(src), str(dst), now, now),
        )
        writer.flush()

        try:
            raw_paths = self._walk_source_paths(src)
            self._current_snapshot.total_files = len(raw_paths)
            self._current_snapshot.stage = "hashing"
            self._emit(force=True)

            use_master = bool(incremental_mode or (master_index_path and str(master_index_path).strip()))
            dest_index = (
                load_master_index(dst, self.db_path.parent, master_index_path)
                if use_master
                else load_library_index(dst)
            )
            discovered, size_groups = self._discover_entries(raw_paths, start_ts)

            with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                self._current_snapshot.duplicates_count = await self._dedup_hashes(pool, size_groups, dest_index)
                chunks = [discovered[i : i + eff_batch] for i in range(0, len(discovered), eff_batch)]
                batches_info = build_batches_info(chunks)
                self._current_snapshot.batches = batches_info
                self._emit(force=True)

                dir_cache: dict[Path, dict[str, Path]] = {}
                cluster_inputs: list[ClusterItem] = []
                processed = 0
                for b_idx, chunk in enumerate(chunks):
                    binfo = batches_info[b_idx]
                    binfo["status"] = "en_proceso"
                    b_t0 = time.monotonic()
                    self._current_snapshot.stage = "metadata"
                    self._current_snapshot.phase_label = "2/4 Clasificando fotos y capturas"
                    self._emit(force=True)
                    for entry in chunk:
                        await self._pause_event.wait()
                        ci = await self._process_one_entry(entry, jid, writer, pool, dir_cache, use_master)
                        if ci is not None:
                            cluster_inputs.append(ci)
                        processed += 1
                        binfo["processed_items"] += 1
                        binfo["elapsed_seconds"] = round(time.monotonic() - b_t0, 3)
                        self._current_snapshot.processed_files = processed
                        self._current_snapshot.items_per_sec = processed / max(0.001, time.monotonic() - start_ts)
                        self._emit()
                    writer.flush()
                    binfo["status"] = "completado"
                    if solo_primer_lote and b_idx == 0 and len(chunks) > 1:
                        break

            writer.flush()
            self._cluster_and_persist(jid, cluster_inputs, writer, time_gap_hours, gps_distance_km)

            has_pending = any(b["status"] == "pendiente" for b in self._current_snapshot.batches)
            final_status = "partial" if (solo_primer_lote and has_pending) else "completed"
            self._current_snapshot.status, self._current_snapshot.stage = final_status, final_status
            self._current_snapshot.phase_label = "4/4 Listo"
            writer.enqueue(
                "UPDATE jobs SET status = ?, stage = ?, total_files = ?, processed_files = ?, "
                "duplicates_count = ?, manual_review_count = ?, updated_at = ? WHERE id = ?",
                (
                    final_status,
                    final_status,
                    self._current_snapshot.total_files,
                    self._current_snapshot.processed_files,
                    self._current_snapshot.duplicates_count,
                    self._current_snapshot.manual_review_count,
                    datetime.now(timezone.utc).isoformat(),
                    jid,
                ),
            )
            writer.flush()
            self._emit(force=True)
            return jid
        except Exception as exc:
            self._current_snapshot.status = "failed"
            mark_job_failed(self.db_path, jid, exc)
            self._emit(force=True)
            raise
        finally:
            writer.close()
