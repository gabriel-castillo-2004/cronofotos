"""Tests for portable .env paths, quarantine tree curation, restore/empty, and LAN guard."""

from __future__ import annotations

import json
from pathlib import Path

from photo_organizer.api.stdlib_server import is_allowed_origin
from photo_organizer.config import OrganizerConfig, _load_dotenv
from photo_organizer.db import init_db, open_connection
from photo_organizer.services.curate_service import (
    apply_swipe_curation,
    empty_quarantine,
    get_curate_queue,
    list_quarantined_items,
    record_curate_decision,
    resolve_media_file_path,
    restore_quarantined_items,
    undo_last_curation,
)


def test_mod28_01_dotenv_and_portable_config(tmp_path: Path, monkeypatch: object) -> None:
    """OrganizerConfig loads EXPORT, DRIVE_MIRROR, and QUARANTINE dirs from .env."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        f'CRONOFOTOS_EXPORT_DIR="{tmp_path / "exp"}"\n'
        'CRONOFOTOS_DRIVE_MIRROR_DIR=\n'
        f'CRONOFOTOS_QUARANTINE_DIR="{tmp_path / "quarantine"}"\n',
        encoding="utf-8",
    )
    for var in ("CRONOFOTOS_EXPORT_DIR", "CRONOFOTOS_DRIVE_MIRROR_DIR", "CRONOFOTOS_QUARANTINE_DIR"):
        monkeypatch.delenv(var, raising=False)  # type: ignore[attr-defined]
    _load_dotenv(env_file)
    cfg = OrganizerConfig(db_path=tmp_path / "data" / "organizer.db", thumb_cache_dir=tmp_path / "data" / "thumbs")
    assert cfg.export_dir == tmp_path / "exp"
    assert cfg.drive_mirror_dir is None
    assert cfg.quarantine_dir == tmp_path / "quarantine"


def test_mod28_02_quarantine_apply_restore_and_empty(tmp_path: Path) -> None:
    """Swipe apply moves to quarantine_dir, deletes Drive mirror, restores, and empties."""
    export_dir = tmp_path / "export"
    mirror_dir = tmp_path / "mirror"
    quarantine_dir = tmp_path / "quarantine"
    db_path = tmp_path / "data" / "organizer.db"
    cfg = OrganizerConfig(
        db_path=db_path,
        thumb_cache_dir=tmp_path / "data" / "thumbs",
        export_dir=export_dir,
        drive_mirror_dir=mirror_dir,
        quarantine_dir=quarantine_dir,
    )
    init_db(db_path)

    rel_keep = Path("2025/2025-01 - Test/keep.jpg")
    rel_drop = Path("2025/2025-01 - Test/drop.jpg")
    rel_drive_only = Path("2025/2025-01 - Test/drive_only.jpg")
    for root in (export_dir, mirror_dir):
        for rel in (rel_keep, rel_drop):
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"imgdata")
    p_drive = mirror_dir / rel_drive_only
    p_drive.parent.mkdir(parents=True, exist_ok=True)
    p_drive.write_bytes(b"driveonly")

    with open_connection(db_path) as conn:
        conn.execute(
            "INSERT INTO jobs (id, source_dir, dest_dir, status, stage, created_at, updated_at) "
            "VALUES ('j1', '/src', ?, 'completed', 'completed', '2025-01-01', '2025-01-01')",
            (str(export_dir),),
        )
        conn.execute(
            "INSERT INTO media_items (id, job_id, source_path, ext, size_bytes, sha256, is_duplicate, "
            "captured_at, target_folder, target_filename, export_state) VALUES "
            "('k1', 'j1', '/src/k1.jpg', '.jpg', 7, 'sha_keep', 0, '2025-01-02T10:00:00Z', "
            "'01_Recuerdos/2025/2025-01 - Test', 'keep.jpg', 'EXPORTED'),"
            "('d1', 'j1', '/src/d1.jpg', '.jpg', 7, 'sha_drop', 0, '2025-01-02T10:05:00Z', "
            "'01_Recuerdos/2025/2025-01 - Test', 'drop.jpg', 'EXPORTED'),"
            "('d2', 'j1', '/src/d2.jpg', '.jpg', 9, 'sha_drive', 0, '2025-01-02T10:06:00Z', "
            "'01_Recuerdos/2025/2025-01 - Test', 'drive_only.jpg', 'EXPORTED')"
        )

    body = apply_swipe_curation(db_path, cfg, ["d1", "d2"], job_id="j1")
    assert body["quarantined_count"] == 2
    assert body["moved_files"] == 2
    assert body["deleted_mirror_files"] == 1
    assert (quarantine_dir / rel_drop).is_file()
    assert (quarantine_dir / rel_drive_only).is_file()
    assert not (export_dir / rel_drop).exists()
    assert not (mirror_dir / rel_drop).exists()
    assert not (mirror_dir / rel_drive_only).exists()

    q_list = list_quarantined_items(db_path, job_id="j1")
    assert q_list["total"] == 2

    res_restore = restore_quarantined_items(db_path, cfg, ["d1"], job_id="j1")
    assert res_restore["restored_count"] == 1
    assert (export_dir / rel_drop).is_file()
    assert (mirror_dir / rel_drop).is_file()
    assert not (quarantine_dir / rel_drop).exists()

    res_empty = empty_quarantine(db_path, cfg, job_id="j1")
    assert res_empty["excluded_count"] == 1
    assert res_empty["deleted_files"] == 1
    assert not (quarantine_dir / rel_drive_only).exists()

    with open_connection(db_path) as conn:
        row = conn.execute(
            "SELECT export_state, is_duplicate, sha256 FROM media_items WHERE id = 'd2'"
        ).fetchone()
    assert tuple(row) == ("EXCLUDED", 0, "sha_drive")

    cat = json.loads((export_dir / "_CATALOGO_MULTIMEDIA.json").read_text(encoding="utf-8"))
    assert cat["total_photos"] == 2
    assert resolve_media_file_path(db_path, cfg, "k1") == export_dir / rel_keep

    queue = get_curate_queue(db_path, cfg)
    assert queue["job_id"] == "j1"
    assert queue["total_items"] == 2
    assert len(queue["folders"]) == 1


def test_mod28_03_lan_origin_guard() -> None:
    """Private LAN, Tailscale CGNAT, and MagicDNS hosts are allowed while arbitrary hosts stay blocked."""
    assert is_allowed_origin("POST", "192.168.1.50:8000", "http://192.168.1.50:8000")[0] is True
    assert is_allowed_origin("POST", "100.64.0.1:8000", "http://100.64.0.1:8000")[0] is True
    assert is_allowed_origin("POST", "laptop.tailnet.ts.net:8000", "http://laptop.tailnet.ts.net:8000")[0] is True
    assert is_allowed_origin("POST", "evil.com:8000", "http://evil.com:8000")[0] is False


def test_mod28_04_realtime_decisions_undo_and_apply_pending(tmp_path: Path) -> None:
    """Decisions persist across queue reloads, undo reverts pending & quarantined, and apply uses PENDING_QUARANTINE."""
    export_dir = tmp_path / "export"
    mirror_dir = tmp_path / "mirror"
    quarantine_dir = tmp_path / "quarantine"
    db_path = tmp_path / "data" / "organizer.db"
    cfg = OrganizerConfig(
        db_path=db_path,
        thumb_cache_dir=tmp_path / "data" / "thumbs",
        export_dir=export_dir,
        drive_mirror_dir=mirror_dir,
        quarantine_dir=quarantine_dir,
    )
    init_db(db_path)

    rel_a = Path("2025/2025-02 - Trip/a.jpg")
    rel_b = Path("2025/2025-02 - Trip/b.jpg")
    for root in (export_dir, mirror_dir):
        for rel in (rel_a, rel_b):
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"img")

    with open_connection(db_path) as conn:
        conn.execute(
            "INSERT INTO jobs (id, source_dir, dest_dir, status, stage, created_at, updated_at) "
            "VALUES ('j2', '/src', ?, 'completed', 'completed', '2025-02-01', '2025-02-01')",
            (str(export_dir),),
        )
        conn.execute(
            "INSERT INTO media_items (id, job_id, source_path, ext, size_bytes, sha256, is_duplicate, "
            "captured_at, target_folder, target_filename, export_state) VALUES "
            "('a1', 'j2', '/src/a.jpg', '.jpg', 3, 'sha_a', 0, '2025-02-02T10:00:00Z', "
            "'01_Recuerdos/2025/2025-02 - Trip', 'a.jpg', 'EXPORTED'),"
            "('b1', 'j2', '/src/b.jpg', '.jpg', 3, 'sha_b', 0, '2025-02-02T10:01:00Z', "
            "'01_Recuerdos/2025/2025-02 - Trip', 'b.jpg', 'EXPORTED')"
        )

    assert record_curate_decision(db_path, "a1", "KEEP")["curation_status"] == "KEEP"
    assert record_curate_decision(db_path, "b1", "PENDING_QUARANTINE")["curation_status"] == "PENDING_QUARANTINE"

    q_unreviewed = get_curate_queue(db_path, cfg, job_id="j2")
    assert q_unreviewed["total_items"] == 0
    assert q_unreviewed["kept_count"] == 1
    assert q_unreviewed["pending_quarantine_count"] == 1

    q_with_kept = get_curate_queue(db_path, cfg, job_id="j2", include_kept=True)
    assert q_with_kept["total_items"] == 1
    assert q_with_kept["items"][0]["id"] == "a1"
    assert q_with_kept["items"][0]["preview_url"] == "/api/media/a1/file"

    # Undo b1 (PENDING_QUARANTINE) -> back to UNREVIEWED
    undo1 = undo_last_curation(db_path, cfg, job_id="j2")
    assert undo1["restored"] is True
    assert undo1["previous_status"] == "PENDING_QUARANTINE"
    assert undo1["item"]["id"] == "b1"
    assert get_curate_queue(db_path, cfg, job_id="j2")["pending_quarantine_count"] == 0

    # Mark b1 again and apply with empty list -> picks up PENDING_QUARANTINE & backs up DB
    record_curate_decision(db_path, "b1", "PENDING_QUARANTINE")
    applied = apply_swipe_curation(db_path, cfg, [], job_id="j2")
    assert applied["quarantined_count"] == 1
    assert (quarantine_dir / rel_b).is_file()
    assert not (export_dir / rel_b).exists()
    assert not (mirror_dir / rel_b).exists()
    assert (mirror_dir / "_respaldo_db" / "organizer.db").is_file()

    # Undo already-QUARANTINED b1 -> restores file from quarantine back to export & mirror
    undo2 = undo_last_curation(db_path, cfg, job_id="j2")
    assert undo2["restored"] is True
    assert undo2["previous_status"] == "QUARANTINED"
    assert (export_dir / rel_b).is_file()
    assert (mirror_dir / rel_b).is_file()
    assert not (quarantine_dir / rel_b).exists()
