"""Tests for Micro-fase A3: AI thumbnail sampling, folder_descriptions, and catalog enrichment."""

from __future__ import annotations

import http.server
import json
import subprocess
import threading
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from photo_organizer.config import OrganizerConfig
from photo_organizer.db import init_db, open_connection
from photo_organizer.main import _LocalAppCore, _make_stdlib_handler
from photo_organizer.services.ai_catalog_enricher import select_representative_thumbs
from photo_organizer.services.catalog_service import CATALOG_JSON_FILENAME, CATALOG_MD_FILENAME, generate_master_catalog
from photo_organizer.thumbnails import ThumbnailCache


def _seed_enrich_job(tmp_path: Path, count: int = 8) -> tuple[OrganizerConfig, str, Path, Path]:
    data_dir = tmp_path / "data"
    src_dir = tmp_path / "src"
    dest_dir = tmp_path / "dest"
    src_dir.mkdir(parents=True, exist_ok=True)
    cfg = OrganizerConfig(db_path=data_dir / "organizer.db", thumb_cache_dir=data_dir / "thumbs")
    init_db(cfg.db_path)
    job_id = "job-a3"
    rows = []
    for idx in range(1, count + 1):
        img = src_dir / f"img_{idx:02d}.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0" + f"img{idx}".encode("ascii") * 40)
        rows.append(
            (
                f"m{idx}",
                job_id,
                str(img),
                ".jpg",
                len(img.read_bytes()),
                f"sha{idx}",
                0,
                f"2024-08-{10 + idx:02d}T12:00:00",
                "Casa Cocotitlán",
                "01_Recuerdos/2024/2024-08 - Google Fotos",
                f"2024-08-{10 + idx:02d}_12-00-00_001.jpg",
                "EXPORTED",
            )
        )
    with open_connection(cfg.db_path) as conn:
        conn.execute(
            "INSERT INTO jobs (id, source_dir, dest_dir, status, stage, created_at, updated_at) "
            "VALUES (?, ?, ?, 'completed', 'completed', '2024-08-01', '2024-08-01')",
            (job_id, str(src_dir), str(dest_dir)),
        )
        conn.executemany(
            "INSERT INTO media_items (id, job_id, source_path, ext, size_bytes, sha256, is_duplicate, "
            "captured_at, location_label, target_folder, target_filename, export_state) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    return cfg, job_id, src_dir, dest_dir


def test_mod27_a3_01_thumb_sampling_3_to_6(tmp_path: Path) -> None:
    """select_representative_thumbs picks between 3 and 6 thumbnails distributed across items."""
    cfg, job_id, _src, _dest = _seed_enrich_job(tmp_path, count=8)
    thumbs = ThumbnailCache(cfg.thumb_cache_dir)
    with open_connection(cfg.db_path) as conn:
        items = conn.execute(
            "SELECT id, source_path, ext, sha256 FROM media_items WHERE job_id = ? ORDER BY captured_at ASC",
            (job_id,),
        ).fetchall()
    sampled = select_representative_thumbs(thumbs, items, min_count=3, max_count=6)
    assert 3 <= len(sampled) <= 6
    assert all(p.is_file() for p in sampled)


def test_mod27_a3_02_enrich_persists_descriptions_and_updates_catalog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/ai/enrich-catalog renames generic folders, saves folder_descriptions, and updates MD/JSON."""
    import photo_organizer.adapters.ai_agy_client as agy_client
    import photo_organizer.services.ai_catalog_enricher as enricher

    cfg, job_id, _src, dest_dir = _seed_enrich_job(tmp_path, count=6)
    monkeypatch.setattr(enricher, "resolve_agy_binary", lambda _cmd: ("agy", True))

    def _fake_run(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        assert "--add-dir" in argv
        payload = {
            "title": "Reunión Familiar en Cocotitlán",
            "summary": "Comida familiar de fin de semana en Casa Cocotitlán.",
            "keywords": ["familia", "comida", "Cocotitlán"],
        }
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(agy_client.subprocess, "run", _fake_run)
    core = _LocalAppCore(cfg)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_stdlib_handler(core))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        req = urllib.request.Request(
            f"{base_url}/api/ai/enrich-catalog",
            data=json.dumps({"job_id": job_id}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            assert resp.status == 200
            res = json.loads(resp.read().decode("utf-8"))
        assert res["enriched_folders"] == 1
        assert res["renamed_folders"] == 1

        new_folder = "01_Recuerdos/2024/2024-08 - Reunión Familiar en Cocotitlán"
        with open_connection(cfg.db_path) as conn:
            tf = conn.execute(
                "SELECT DISTINCT target_folder FROM media_items WHERE job_id = ?", (job_id,)
            ).fetchone()[0]
            fd = conn.execute("SELECT * FROM folder_descriptions WHERE folder_path = ?", (new_folder,)).fetchone()
        assert tf == new_folder
        assert fd is not None
        assert "Comida familiar" in fd["summary"]
        assert "Cocotitlán" in fd["keywords_json"]

        generate_master_catalog(cfg.db_path, dest_dir, job_id=job_id)
        md_text = (dest_dir / CATALOG_MD_FILENAME).read_text(encoding="utf-8")
        json_data = json.loads((dest_dir / CATALOG_JSON_FILENAME).read_text(encoding="utf-8"))
        assert "Comida familiar de fin de semana en Casa Cocotitlán." in md_text
        assert "Cocotitlán" in md_text
        assert json_data["folders"][0]["target_folder"] == "2024/2024-08 - Reunión Familiar en Cocotitlán"
    finally:
        server.shutdown()
        server.server_close()
