"""Tests for Fase 3: keyboard triage batch-classify, custom GPS places, and export summary."""

from __future__ import annotations

import http.server
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from photo_organizer.adapters.geocoder import offline_reverse_geocode
from photo_organizer.config import OrganizerConfig
from photo_organizer.db import init_db, open_connection
from photo_organizer.main import _LocalAppCore, _make_stdlib_handler

STATIC_DIR = Path(__file__).resolve().parents[1] / "src" / "photo_organizer" / "static"


def _http_json(method: str, base_url: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(f"{base_url}{path}", data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _seed_triage_job(tmp_path: Path) -> tuple[_LocalAppCore, str, Path, Path]:
    data_dir = tmp_path / "data"
    src_dir = tmp_path / "src"
    dest_dir = tmp_path / "dest"
    src_dir.mkdir(parents=True, exist_ok=True)
    for name in ("rev1.jpg", "rev2.png", "rev3.jpg", "rev4.jpg", "dup1.jpg", "ok1.jpg"):
        (src_dir / name).write_bytes(b"\xff\xd8\xff\xe0" + name.encode("utf-8") * 50)

    cfg = OrganizerConfig(db_path=data_dir / "organizer.db", thumb_cache_dir=data_dir / "thumbs")
    init_db(cfg.db_path)
    core = _LocalAppCore(cfg)
    job_id = "job-mod26"
    rows = [
        ("r1", str(src_dir / "rev1.jpg"), ".jpg", 1000, "s1", 0, "_Revision_Manual", "r1.jpg", "PENDING_EXPORT"),
        ("r2", str(src_dir / "rev2.png"), ".png", 2000, "s2", 0, "_Revision_Manual", "r2.png", "PENDING_EXPORT"),
        ("r3", str(src_dir / "rev3.jpg"), ".jpg", 3000, "s3", 0, "_Revision_Manual", "r3.jpg", "PENDING_EXPORT"),
        ("r4", str(src_dir / "rev4.jpg"), ".jpg", 4000, "s4", 0, "_Revision_Manual", "r4.jpg", "PENDING_EXPORT"),
        ("d1", str(src_dir / "dup1.jpg"), ".jpg", 5000, "s5", 1, "01_Recuerdos/2024/2024-08", "d1.jpg",
         "PENDING_EXPORT"),
        ("ok1", str(src_dir / "ok1.jpg"), ".jpg", 6000, "s6", 0, "01_Recuerdos/2024/2024-08", "ok1.jpg",
         "PENDING_EXPORT"),
    ]
    with open_connection(cfg.db_path) as conn:
        conn.execute(
            "INSERT INTO jobs (id, source_dir, dest_dir, status, stage, created_at, updated_at) "
            "VALUES (?, ?, ?, 'completed', 'completed', '2024-08-01', '2024-08-01')",
            (job_id, str(src_dir), str(dest_dir)),
        )
        conn.executemany(
            "INSERT INTO media_items (id, job_id, source_path, ext, size_bytes, sha256, is_duplicate, "
            "target_folder, target_filename, export_state) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(rid, job_id, sp, ext, sz, sha, dup, tf, fn, es) for rid, sp, ext, sz, sha, dup, tf, fn, es in rows],
        )
    return core, job_id, src_dir, dest_dir


def test_mod26_01_batch_classify_and_export_summary(tmp_path: Path) -> None:
    """POST /api/media/batch-classify moves/excludes items and GET /api/export/summary computes dry-run metrics."""
    core, job_id, src_dir, dest_dir = _seed_triage_job(tmp_path)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_stdlib_handler(core))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        st_sum0, sum0 = _http_json("GET", base_url, f"/api/export/summary?job_id={job_id}")
        assert st_sum0 == 200
        assert sum0["ready_count"] == 1
        assert sum0["duplicates_count"] == 1
        assert sum0["manual_review_count"] == 4
        assert sum0["total_bytes"] == 6000
        assert not dest_dir.exists()

        st_bc, bc_res = _http_json(
            "POST",
            base_url,
            "/api/media/batch-classify",
            {
                "job_id": job_id,
                "items": [
                    {"item_id": "r1", "action": "memories", "year_month": "2024-09"},
                    {"item_id": "r2", "action": "captures", "year_month": "2024-09"},
                    {"item_id": "r3", "action": "social", "year_month": "2024-09"},
                    {"item_id": "r4", "action": "exclude"},
                ],
            },
        )
        assert st_bc == 200
        assert bc_res["updated"] == 4
        assert bc_res["excluded"] == 1
        assert (src_dir / "rev4.jpg").is_file()

        with open_connection(core.cfg.db_path) as conn:
            by_id = {
                r["id"]: dict(r)
                for r in conn.execute(
                    "SELECT id, target_folder, is_manual_folder, export_state FROM media_items WHERE job_id = ?",
                    (job_id,),
                ).fetchall()
            }
        assert by_id["r1"]["target_folder"] == "01_Recuerdos/2024/2024-09"
        assert by_id["r1"]["is_manual_folder"] == 1
        assert by_id["r2"]["target_folder"] == "02_Capturas_y_Documentos/2024"
        assert by_id["r3"]["target_folder"] == "03_Redes_y_Descargas/2024"
        assert by_id["r4"]["export_state"] == "EXCLUDED"

        st_sum1, sum1 = _http_json("GET", base_url, f"/api/export/summary?job_id={job_id}")
        assert st_sum1 == 200
        assert sum1["ready_count"] == 4
        assert sum1["manual_review_count"] == 0
        assert sum1["total_bytes"] == 12000
    finally:
        server.shutdown()
        server.server_close()


def test_mod26_02_custom_places_crud_and_haversine_priority(tmp_path: Path) -> None:
    """Custom GPS places take priority over generic geocoding within radius_km via Haversine distance."""
    cfg = OrganizerConfig(db_path=tmp_path / "data" / "organizer.db", thumb_cache_dir=tmp_path / "thumbs")
    init_db(cfg.db_path)
    core = _LocalAppCore(cfg)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_stdlib_handler(core))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        st_post, created = _http_json(
            "POST",
            base_url,
            "/api/settings/places",
            {"name": "Casa", "lat": 19.4326, "lon": -99.1332, "radius_km": 1.5},
        )
        assert st_post == 200
        assert created["name"] == "Casa"

        st_list, listed = _http_json("GET", base_url, "/api/settings/places")
        assert st_list == 200
        assert any(p["name"] == "Casa" for p in listed["places"])

        # Within 1.5 km -> returns "Casa" instead of "Ciudad de México, MX"
        assert offline_reverse_geocode(19.4330, -99.1335, db_path=cfg.db_path) == "Casa"
        # Outside 1.5 km -> falls back to generic geocoder
        far = offline_reverse_geocode(19.4800, -99.1800, db_path=cfg.db_path)
        assert far is not None and far != "Casa"

        st_del, del_res = _http_json("DELETE", base_url, f"/api/settings/places/{created['id']}")
        assert st_del == 200
        assert del_res["deleted"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_mod26_03_ui_triage_places_and_export_summary_controls() -> None:
    """UI exposes triage modal with keyboard shortcuts, custom places settings, and export summary modal."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = "\n".join(p.read_text(encoding="utf-8") for p in sorted((STATIC_DIR / "js").glob("*.js")))
    for required_id in ("triage-modal", "places-section", "export-summary-modal", "btn-export-confirm"):
        assert required_id in html
    for tok in (
        "ArrowLeft",
        "ArrowRight",
        "Backspace",
        "/api/media/batch-classify",
        "/api/settings/places",
        "/api/export/summary",
    ):
        assert tok in js
