"""Reference people and background face-cluster discovery service."""

from __future__ import annotations

import json
import mimetypes
import re
import threading
import uuid
from pathlib import Path
from typing import Any

from photo_organizer.config import IMAGE_EXTENSIONS, PEOPLE_IMAGE_EXTENSIONS
from photo_organizer.db import open_connection
from photo_organizer.services.smart_albums_service import ApiError
from photo_organizer.thumbnails import discover_frequent_faces, load_face_clusters, update_face_cluster


class PeopleFacesService:
    """Manages people_dir reference images and async face-cluster discovery."""

    def __init__(self, db_path: Path, data_dir: Path, people_dir: Path) -> None:
        self.db_path = db_path
        self.data_dir = data_dir
        self.people_dir = people_dir
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {
            "status": "idle",
            "job_id": None,
            "processed": 0,
            "total": 0,
            "clusters_found": 0,
            "error": None,
        }

    def face_clusters_dir(self) -> Path:
        return self.data_dir / "face_clusters"

    def _read_people_index(self) -> list[dict[str, Any]]:
        idx_path = self.people_dir / "people.json"
        if not idx_path.is_file():
            return []
        try:
            raw = json.loads(idx_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(raw, list):
            return []
        return [
            e
            for e in raw
            if isinstance(e, dict) and (fn := str(e.get("filename") or "")) and (self.people_dir / fn).is_file()
        ]

    def _write_people_index(self, entries: list[dict[str, Any]]) -> None:
        self.people_dir.mkdir(parents=True, exist_ok=True)
        (self.people_dir / "people.json").write_text(
            json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def list_people(self) -> dict[str, Any]:
        return {"people": self._read_people_index()}

    def add_person(self, label: str, filename: str, data: bytes) -> dict[str, Any]:
        clean_label = (label or "").strip()
        if not clean_label:
            raise ApiError(400, "La etiqueta de la persona es obligatoria")
        if not data:
            raise ApiError(400, "El archivo de imagen está vacío")
        ext = Path(filename or "foto.jpg").suffix.lower() or ".jpg"
        if ext not in PEOPLE_IMAGE_EXTENSIONS:
            raise ApiError(400, f"Formato de imagen no soportado: {ext}")
        self.people_dir.mkdir(parents=True, exist_ok=True)
        person_id = uuid.uuid4().hex[:12]
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", clean_label).strip("_") or "persona"
        stored_name = f"{slug}__{person_id}{ext}"
        (self.people_dir / stored_name).write_bytes(data)
        entry = {
            "id": person_id,
            "label": clean_label,
            "filename": stored_name,
            "url": f"/api/people/{person_id}/image",
        }
        entries = self._read_people_index()
        entries.append(entry)
        self._write_people_index(entries)
        return {"person": entry, **entry}

    def delete_person(self, person_id: str) -> dict[str, Any]:
        entries = self._read_people_index()
        target = next((e for e in entries if str(e.get("id")) == person_id), None)
        if target is None:
            raise ApiError(404, "Persona no encontrada")
        (self.people_dir / str(target.get("filename") or "")).unlink(missing_ok=True)
        self._write_people_index([e for e in entries if str(e.get("id")) != person_id])
        return {"deleted": True, "id": person_id}

    def get_person_image(self, person_id: str) -> tuple[bytes, str]:
        target = next((e for e in self._read_people_index() if str(e.get("id")) == person_id), None)
        if target is None:
            raise ApiError(404, "Persona no encontrada")
        fpath = self.people_dir / str(target.get("filename") or "")
        if not fpath.is_file():
            raise ApiError(404, "Imagen de referencia no encontrada")
        ctype, _ = mimetypes.guess_type(str(fpath))
        return fpath.read_bytes(), (ctype or "image/jpeg")

    def get_face_discovery_status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def start_face_discovery(self, job_id: str | None = None, active_job_id: str | None = None) -> dict[str, Any]:
        conn = open_connection(self.db_path)
        try:
            jid = job_id or active_job_id
            if not jid:
                row = conn.execute("SELECT id FROM jobs ORDER BY created_at DESC LIMIT 1").fetchone()
                jid = str(row["id"]) if row else None
            if not jid:
                raise ApiError(404, "No hay un trabajo escaneado para analizar rostros")
            rows = conn.execute(
                "SELECT id, source_path, ext FROM media_items WHERE job_id = ? "
                "ORDER BY COALESCE(captured_at, '') ASC, source_path ASC",
                (jid,),
            ).fetchall()
        finally:
            conn.close()

        media_records = [
            {"id": str(r["id"]), "source_path": str(r["source_path"]), "ext": str(r["ext"] or "")}
            for r in rows
            if str(r["ext"] or "").lower() in IMAGE_EXTENSIONS
        ]
        with self._lock:
            self._state = {
                "status": "running",
                "job_id": jid,
                "processed": 0,
                "total": len(media_records),
                "clusters_found": 0,
                "error": None,
            }
            snapshot = dict(self._state)

        def _run() -> None:
            def _on_prog(proc: int, tot: int, found: int) -> None:
                with self._lock:
                    self._state.update({"processed": proc, "total": tot, "clusters_found": found})

            try:
                clusters = discover_frequent_faces(media_records, self.data_dir, progress_cb=_on_prog)
                with self._lock:
                    self._state.update(
                        {"status": "completed", "processed": len(media_records), "clusters_found": len(clusters)}
                    )
            except Exception as exc:
                with self._lock:
                    self._state.update({"status": "failed", "error": str(exc)})

        threading.Thread(target=_run, daemon=True).start()
        return snapshot

    def list_face_clusters(self, *, include_ignored: bool = False) -> dict[str, Any]:
        return {
            "clusters": load_face_clusters(self.face_clusters_dir(), include_ignored=include_ignored),
            "discovery": self.get_face_discovery_status(),
        }

    def update_face_cluster_entry(
        self, cluster_id: str, *, label: str | None = None, ignored: bool | None = None
    ) -> dict[str, Any]:
        updated = update_face_cluster(self.face_clusters_dir(), cluster_id, label=label, ignored=ignored)
        if updated is None:
            raise ApiError(404, "Clúster facial no encontrado")
        return {"cluster": updated, **updated}

    def get_face_cluster_image(self, cluster_id: str) -> tuple[bytes, str]:
        fdir = self.face_clusters_dir()
        img_path = fdir / f"{cluster_id}.jpg"
        if not img_path.is_file() and (jf := fdir / f"{cluster_id}.json").is_file():
            try:
                cp = Path(str(json.loads(jf.read_text(encoding="utf-8")).get("crop_path") or ""))
                if cp.is_file():
                    img_path = cp
            except (OSError, json.JSONDecodeError):
                pass
        if not img_path.is_file():
            raise ApiError(404, "Miniatura de rostro no encontrada")
        ctype, _ = mimetypes.guess_type(str(img_path))
        return img_path.read_bytes(), (ctype or "image/jpeg")
