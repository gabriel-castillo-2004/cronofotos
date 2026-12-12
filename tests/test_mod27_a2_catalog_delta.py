"""Tests for Micro-fase A2: master MD/JSON catalog, delta export, and folder snap."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from photo_organizer.config import OrganizerConfig
from photo_organizer.db import init_db, open_connection
from photo_organizer.media import MediaMetadataService
from photo_organizer.services.catalog_service import (
    CATALOG_JSON_FILENAME,
    CATALOG_MD_FILENAME,
    load_exported_folder_hints,
    snap_to_existing_folder,
)
from photo_organizer.services.export_service import run_two_phase_export


def _write_media(path: Path, payload: bytes) -> tuple[str, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return hashlib.sha256(payload).hexdigest(), len(payload)


def test_mod27_a2_01_catalog_generation_and_delta_export(tmp_path: Path) -> None:
    """Export generates _CATALOGO_MULTIMEDIA.md/.json and delta export skips EXPORTED/EXCLUDED items."""
    data_dir = tmp_path / "data"
    src_dir = tmp_path / "src"
    dest_dir = tmp_path / "dest"
    cfg = OrganizerConfig(db_path=data_dir / "organizer.db", thumb_cache_dir=data_dir / "thumbs")
    init_db(cfg.db_path)

    sha1, sz1 = _write_media(src_dir / "a.jpg", b"\xff\xd8\xff\xe0foto1" * 100)
    sha2, sz2 = _write_media(src_dir / "b.mp4", b"\x00\x00\x00\x18ftypmp42" * 100)
    sha3, sz3 = _write_media(src_dir / "excl.jpg", b"\xff\xd8\xff\xe0excl" * 50)
    sha4, sz4 = _write_media(src_dir / "dup.jpg", b"\xff\xd8\xff\xe0foto1" * 100)

    job_id = "job-a2-delta"
    with open_connection(cfg.db_path) as conn:
        conn.execute(
            "INSERT INTO jobs (id, source_dir, dest_dir, status, stage, created_at, updated_at) "
            "VALUES (?, ?, ?, 'completed', 'completed', '2024-08-01', '2024-08-01')",
            (job_id, str(src_dir), str(dest_dir)),
        )
        rows = [
            ("m1", str(src_dir / "a.jpg"), ".jpg", sz1, sha1, 0, "2024-08-10T12:00:00", "Casa Cocotitlán",
             "01_Recuerdos/2024/2024-08 - Casa Cocotitlán", "2024-08-10_12-00-00_001.jpg", "PENDING_EXPORT",
             json.dumps({"tags": ["familia"]})),
            ("m2", str(src_dir / "b.mp4"), ".mp4", sz2, sha2, 0, "2024-08-10T12:05:00", "Casa Cocotitlán",
             "01_Recuerdos/2024/2024-08 - Casa Cocotitlán", "2024-08-10_12-05-00_001.mp4", "PENDING_EXPORT",
             "{}"),
            ("m3", str(src_dir / "excl.jpg"), ".jpg", sz3, sha3, 0, "2024-08-10T12:10:00", None,
             "_Revision_Manual", "excl.jpg", "EXCLUDED", "{}"),
            ("m4", str(src_dir / "dup.jpg"), ".jpg", sz4, sha4, 1, "2024-08-10T12:15:00", None,
             "_Duplicados", "dup.jpg", "PENDING_EXPORT", "{}"),
        ]
        conn.executemany(
            "INSERT INTO media_items (id, job_id, source_path, ext, size_bytes, sha256, is_duplicate, "
            "captured_at, location_label, target_folder, target_filename, export_state, metadata_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(rid, job_id, sp, ext, sz, sha, dup, cap, loc, tf, fn, es, mj)
             for rid, sp, ext, sz, sha, dup, cap, loc, tf, fn, es, mj in rows],
        )

    svc = MediaMetadataService()
    res1 = run_two_phase_export(cfg.db_path, job_id, dest_dir, svc, incremental_mode=True)
    assert res1["exported"] == 2
    assert res1["only_pending"] is True
    assert not (dest_dir / "_Revision_Manual" / "excl.jpg").exists()

    md_path = dest_dir / CATALOG_MD_FILENAME
    json_path = dest_dir / CATALOG_JSON_FILENAME
    assert md_path.is_file() and json_path.is_file()
    md_text = md_path.read_text(encoding="utf-8")
    assert "2024/2024-08 - Casa Cocotitlán" in md_text
    assert "01_Recuerdos/2024/2024-08 - Casa Cocotitlán" not in md_text
    assert "Casa Cocotitlán" in md_text
    assert "familia" in md_text

    cat_data = json.loads(json_path.read_text(encoding="utf-8"))
    assert cat_data["total_photos"] == 1
    assert cat_data["total_videos"] == 1
    assert len(cat_data["folders"]) == 1
    assert cat_data["folders"][0]["target_folder"] == "2024/2024-08 - Casa Cocotitlán"

    # Add a new pending item in a second delta export; m1 and m2 must NOT be re-copied
    sha5, sz5 = _write_media(src_dir / "new2.jpg", b"\xff\xd8\xff\xe0new2" * 80)
    with open_connection(cfg.db_path) as conn:
        conn.execute(
            "INSERT INTO media_items (id, job_id, source_path, ext, size_bytes, sha256, is_duplicate, "
            "captured_at, location_label, target_folder, target_filename, export_state) "
            "VALUES (?, ?, ?, '.jpg', ?, ?, 0, '2024-09-01T10:00:00', 'Oficina Lomas', "
            "'01_Recuerdos/2024/2024-09 - Oficina Lomas', '2024-09-01_10-00-00_001.jpg', 'PENDING_EXPORT')",
            ("m5", job_id, str(src_dir / "new2.jpg"), sz5, sha5),
        )
    res2 = run_two_phase_export(cfg.db_path, job_id, dest_dir, svc, incremental_mode=True)
    assert res2["exported"] == 1
    cat_data2 = json.loads(json_path.read_text(encoding="utf-8"))
    assert cat_data2["total_photos"] == 2
    assert len(cat_data2["folders"]) == 2


def test_mod27_a2_02_snap_to_existing_folders(tmp_path: Path) -> None:
    """New-wave 01_Recuerdos items snap to an existing EXPORTED folder with matching month and location."""
    db_path = tmp_path / "data" / "organizer.db"
    dest_dir = tmp_path / "dest"
    init_db(db_path)
    with open_connection(db_path) as conn:
        conn.execute(
            "INSERT INTO jobs (id, source_dir, dest_dir, status, stage, created_at, updated_at) "
            "VALUES ('j1', '/src', ?, 'completed', 'completed', '2024-08-01', '2024-08-01')",
            (str(dest_dir),),
        )
        conn.execute(
            "INSERT INTO media_items (id, job_id, source_path, ext, captured_at, location_label, "
            "target_folder, target_filename, export_state) VALUES "
            "('e1', 'j1', '/src/e1.jpg', '.jpg', '2024-08-12T10:00:00', 'Casa Cocotitlán', "
            "'01_Recuerdos/2024/2024-08 - Viaje Familiar Casa', 'a.jpg', 'EXPORTED')"
        )
    hints = load_exported_folder_hints(db_path, dest_dir)
    snapped = snap_to_existing_folder(
        "01_Recuerdos/2024/2024-08 - Casa Cocotitlán",
        "Casa Cocotitlán",
        "2024-08-15T14:00:00",
        hints,
    )
    assert snapped == "01_Recuerdos/2024/2024-08 - Viaje Familiar Casa"
