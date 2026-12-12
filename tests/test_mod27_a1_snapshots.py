"""Tests for Micro-fase A1: generic Takeout name cleanup and tree snapshots."""

from __future__ import annotations

import http.server
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from photo_organizer.config import OrganizerConfig
from photo_organizer.db import init_db, open_connection
from photo_organizer.domain.taxonomy import clean_generic_folder_name, is_generic_export_name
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


def test_mod27_01_generic_takeout_name_helpers() -> None:
    """Domain helpers detect and strip generic Takeout/camera folder suffixes."""
    for name in ("Google Fotos", "Google Photos", "Takeout", "Camera", "DCIM"):
        assert is_generic_export_name(name) is True
    assert is_generic_export_name("Boda en Oaxaca") is False

    assert (
        clean_generic_folder_name("01_Recuerdos/2017/2017-01 - Google Fotos", "Casa Cocotitlán")
        == "01_Recuerdos/2017/2017-01 - Casa Cocotitlán"
    )
    assert clean_generic_folder_name("01_Recuerdos/2014/2014-01 - Takeout", None) == "01_Recuerdos/2014/2014-01"
    assert (
        clean_generic_folder_name("01_Recuerdos/2024/2024-05 - Viaje Chiapas", "Madrid, ES")
        == "01_Recuerdos/2024/2024-05 - Viaje Chiapas"
    )


def test_mod27_02_clean_generic_names_and_snapshots_roundtrip(tmp_path: Path) -> None:
    """POST /api/tree/clean-generic-names and snapshot create/list/restore work end-to-end."""
    cfg = OrganizerConfig(db_path=tmp_path / "data" / "organizer.db", thumb_cache_dir=tmp_path / "thumbs")
    init_db(cfg.db_path)
    core = _LocalAppCore(cfg)
    job_id = "job-mod27"

    with open_connection(cfg.db_path) as conn:
        conn.execute(
            "INSERT INTO jobs (id, source_dir, dest_dir, status, stage, created_at, updated_at) "
            "VALUES (?, ?, ?, 'completed', 'completed', '2024-08-01', '2024-08-01')",
            (job_id, str(tmp_path / "src"), str(tmp_path / "dest")),
        )
        rows = [
            ("i1", "/src/a.jpg", ".jpg", "01_Recuerdos/2017/2017-01 - Google Fotos", "a.jpg", "Casa Cocotitlán", 0,
             "PENDING_EXPORT"),
            ("i2", "/src/b.jpg", ".jpg", "01_Recuerdos/2014/2014-01 - Takeout", "b.jpg", None, 0, "PENDING_EXPORT"),
            ("i3", "/src/c.jpg", ".jpg", "_Revision_Manual", "c.jpg", None, 0, "EXCLUDED"),
        ]
        conn.executemany(
            "INSERT INTO media_items (id, job_id, source_path, ext, target_folder, target_filename, "
            "location_label, is_manual_folder, export_state) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(rid, job_id, sp, ext, tf, fn, loc, man, es) for rid, sp, ext, tf, fn, loc, man, es in rows],
        )

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_stdlib_handler(core))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        st_s1, snap1 = _http_json("POST", base_url, "/api/tree/snapshots", {"job_id": job_id, "name": "Base Inicial"})
        assert st_s1 == 200
        assert snap1["summary"]["total_items"] == 3

        st_cl, cl_res = _http_json("POST", base_url, "/api/tree/clean-generic-names", {"job_id": job_id})
        assert st_cl == 200
        assert cl_res["updated"] == 2

        with open_connection(cfg.db_path) as conn:
            by_id = {
                r["id"]: dict(r)
                for r in conn.execute(
                    "SELECT id, target_folder, is_manual_folder, export_state FROM media_items WHERE job_id = ?",
                    (job_id,),
                ).fetchall()
            }
        assert by_id["i1"]["target_folder"] == "01_Recuerdos/2017/2017-01 - Casa Cocotitlán"
        assert by_id["i2"]["target_folder"] == "01_Recuerdos/2014/2014-01"

        st_ls, ls_res = _http_json("GET", base_url, f"/api/tree/snapshots?job_id={job_id}")
        assert st_ls == 200
        assert any(s["id"] == snap1["id"] and s["name"] == "Base Inicial" for s in ls_res["snapshots"])

        st_rs, rs_res = _http_json("POST", base_url, f"/api/tree/snapshots/{snap1['id']}/restore", {})
        assert st_rs == 200
        assert rs_res["restored"] is True

        with open_connection(cfg.db_path) as conn:
            restored = {
                r["id"]: dict(r)
                for r in conn.execute(
                    "SELECT id, target_folder, is_manual_folder, export_state FROM media_items WHERE job_id = ?",
                    (job_id,),
                ).fetchall()
            }
        assert restored["i1"]["target_folder"] == "01_Recuerdos/2017/2017-01 - Google Fotos"
        assert restored["i2"]["target_folder"] == "01_Recuerdos/2014/2014-01 - Takeout"
        assert restored["i3"]["export_state"] == "EXCLUDED"
    finally:
        server.shutdown()
        server.server_close()


def test_mod27_03_ui_snapshots_and_clean_names_controls() -> None:
    """UI exposes snapshot selector/buttons and generic Takeout cleanup button."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = "\n".join(p.read_text(encoding="utf-8") for p in sorted((STATIC_DIR / "js").glob("*.js")))
    for required_id in ("btn-clean-generic-names", "snapshot-select", "btn-save-snapshot", "btn-restore-snapshot"):
        assert required_id in html
    for ep in ("/api/tree/clean-generic-names", "/api/tree/snapshots"):
        assert ep in js
