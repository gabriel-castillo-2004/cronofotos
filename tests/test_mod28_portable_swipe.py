"""Tests for portable .env paths, Swipe curation apply, and media file resolution."""

from __future__ import annotations

import json
from pathlib import Path

from photo_organizer.config import OrganizerConfig, _load_dotenv
from photo_organizer.db import init_db, open_connection
from photo_organizer.services.curate_service import apply_swipe_curation, resolve_media_file_path


def test_mod28_01_dotenv_and_portable_config(tmp_path: Path, monkeypatch: object) -> None:
    """OrganizerConfig loads CRONOFOTOS_EXPORT_DIR and CRONOFOTOS_DRIVE_MIRROR_DIR from .env."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        f'CRONOFOTOS_EXPORT_DIR="{tmp_path / "exp"}"\n'
        'CRONOFOTOS_DRIVE_MIRROR_DIR=\n',
        encoding="utf-8",
    )
    monkeypatch.delenv("CRONOFOTOS_EXPORT_DIR", raising=False)  # type: ignore[attr-defined]
    monkeypatch.delenv("CRONOFOTOS_DRIVE_MIRROR_DIR", raising=False)  # type: ignore[attr-defined]
    _load_dotenv(env_file)
    cfg = OrganizerConfig(db_path=tmp_path / "data" / "organizer.db", thumb_cache_dir=tmp_path / "data" / "thumbs")
    assert cfg.export_dir == tmp_path / "exp"
    assert cfg.drive_mirror_dir is None


def test_mod28_02_curate_apply_deletes_mirrors_and_regenerates_catalogs(tmp_path: Path) -> None:
    """apply_swipe_curation marks EXCLUDED (keeping hashes), deletes files in both roots, and updates catalogs."""
    export_dir = tmp_path / "export"
    mirror_dir = tmp_path / "mirror"
    db_path = tmp_path / "data" / "organizer.db"
    cfg = OrganizerConfig(
        db_path=db_path,
        thumb_cache_dir=tmp_path / "data" / "thumbs",
        export_dir=export_dir,
        drive_mirror_dir=mirror_dir,
    )
    init_db(db_path)

    rel_keep = Path("2025/2025-01 - Test/keep.jpg")
    rel_drop = Path("2025/2025-01 - Test/drop.jpg")
    for root in (export_dir, mirror_dir):
        for rel in (rel_keep, rel_drop):
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"imgdata")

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
            "'01_Recuerdos/2025/2025-01 - Test', 'drop.jpg', 'EXPORTED')"
        )

    body = apply_swipe_curation(db_path, cfg, ["d1"], job_id="j1")
    assert body["excluded_count"] == 1
    assert body["deleted_files"] == 2
    assert len(body["catalogs_updated"]) == 2

    assert (export_dir / rel_keep).is_file()
    assert (mirror_dir / rel_keep).is_file()
    assert not (export_dir / rel_drop).exists()
    assert not (mirror_dir / rel_drop).exists()

    with open_connection(db_path) as conn:
        row = conn.execute(
            "SELECT export_state, is_duplicate, sha256 FROM media_items WHERE id = 'd1'"
        ).fetchone()
    assert tuple(row) == ("EXCLUDED", 0, "sha_drop")

    for root in (export_dir, mirror_dir):
        assert (root / "_CATALOGO_MULTIMEDIA.md").is_file()
        cat = json.loads((root / "_CATALOGO_MULTIMEDIA.json").read_text(encoding="utf-8"))
        assert cat["total_photos"] == 1

    resolved = resolve_media_file_path(db_path, cfg, "k1")
    assert resolved == export_dir / rel_keep
