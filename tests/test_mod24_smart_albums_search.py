"""Tests for post-delivery modification:
Combined search filters and dynamic smart albums on data/organizer.db:
1. Idempotent SQLite migration creating `smart_albums (id, name, icon, filters_json, created_at, updated_at)`.
2. Smart albums CRUD endpoints (`/api/smart-albums`) with dynamic item counts.
3. Parameterized combined filtering on item listing (`q`, `tags`, `date_from`, `date_to`, `orientation`, `folder`)
   with pagination (`page`, `page_size`) and `total` count.
4. Modern web UI filter bar (debounced search, selectable chips for tags/dates/orientation,
   'Guardar como álbum inteligente' button, and sidebar section with saved albums & dynamic counters)
   plus end-to-end create -> filter -> delete workflow.
"""

from __future__ import annotations

import http.server
import json
import re
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

STATIC_DIR = SRC_DIR / "photo_organizer" / "static"


def _read_static(name: str) -> str:
    if name == "app.js" and not (STATIC_DIR / name).exists():
        return "\n".join(p.read_text(encoding="utf-8") for p in sorted((STATIC_DIR / "js").glob("*.js")))
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def _http_request(
    method: str,
    base_url: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any] | list[Any]]:
    data = json.dumps(json_body).encode("utf-8") if json_body is not None else None
    headers = {"Content-Type": "application/json"} if json_body is not None else {}
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed: dict[str, Any] | list[Any] = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {"detail": raw}
        return exc.code, parsed


def _extract_albums_list(payload: dict[str, Any] | list[Any]) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return payload
    for key in ("albums", "smart_albums", "items"):
        val = payload.get(key)
        if isinstance(val, list):
            return val
    return []


def _seed_media_dataset(db_path: Path, src_dir: Path) -> str:
    from photo_organizer.db import init_db, open_connection

    init_db(db_path)
    src_dir.mkdir(parents=True, exist_ok=True)
    job_id = "job-smart-albums-01"
    rows = [
        (
            "item-1",
            job_id,
            str(src_dir / "playa_sunset.jpg"),
            ".jpg",
            12000,
            "sha-1",
            0,
            0,
            "2024-06-15T18:30:00+00:00",
            None,
            None,
            "Cancun, Playa",
            None,
            json.dumps({"width": 1920, "height": 1080, "tags": ["playa", "verano", "familia"]}),
            "01_Recuerdos/2024/2024-06-15 - Playa",
            "2024-06-15_18-30-00_001.jpg",
            "PENDING_EXPORT",
            "exif_date",
        ),
        (
            "item-2",
            job_id,
            str(src_dir / "playa_portrait.jpg"),
            ".jpg",
            14000,
            "sha-2",
            0,
            0,
            "2024-06-16T10:15:00+00:00",
            None,
            None,
            "Cancun, Playa",
            None,
            json.dumps({"width": 1080, "height": 1920, "tags": ["playa", "retrato"]}),
            "01_Recuerdos/2024/2024-06-15 - Playa",
            "2024-06-16_10-15-00_001.jpg",
            "PENDING_EXPORT",
            "exif_date",
        ),
        (
            "item-3",
            job_id,
            str(src_dir / "navidad_cena.jpg"),
            ".jpg",
            16000,
            "sha-3",
            0,
            0,
            "2024-12-24T21:00:00+00:00",
            None,
            None,
            "Casa Familiar",
            None,
            json.dumps({"width": 1920, "height": 1080, "tags": ["familia", "navidad"]}),
            "01_Recuerdos/2024/2024-12-24 - Navidad",
            "2024-12-24_21-00-00_001.jpg",
            "PENDING_EXPORT",
            "exif_date",
        ),
        (
            "item-4",
            job_id,
            str(src_dir / "Screenshot_20240620.png"),
            ".png",
            8000,
            "sha-4",
            0,
            0,
            "2024-06-20T09:00:00+00:00",
            None,
            None,
            None,
            None,
            json.dumps({"width": 1080, "height": 1080, "tags": ["captura"]}),
            "02_Capturas_y_WhatsApp/2024-06",
            "2024-06-20_09-00-00_001.png",
            "PENDING_EXPORT",
            "screenshot",
        ),
    ]

    conn = open_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO jobs (
                id, source_dir, dest_dir, status, stage, total_files, processed_files, created_at, updated_at
            )
            VALUES (?, ?, ?, 'completed', 'done', ?, ?, '2024-06-01T00:00:00+00:00', '2024-06-01T00:00:00+00:00')
            """,
            (job_id, str(src_dir), str(src_dir.parent / "dest"), len(rows), len(rows)),
        )
        conn.executemany(
            """
            INSERT INTO media_items (
                id, job_id, source_path, ext, size_bytes, sha256, is_duplicate, is_placeholder,
                captured_at, latitude, longitude, location_label, sidecar_path, metadata_json,
                target_folder, target_filename, export_state, route_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.commit()
    finally:
        conn.close()
    return job_id


def test_mod24_01_smart_albums_idempotent_migration(tmp_path: Path) -> None:
    """init_db creates smart_albums table idempotently with required columns and preserves data."""
    from photo_organizer.db import init_db, open_connection

    db_path = tmp_path / "organizer.db"
    init_db(db_path)
    init_db(db_path)  # Second call must be idempotent

    conn = open_connection(db_path)
    try:
        cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(smart_albums)").fetchall()}
        expected_cols = {"id", "name", "icon", "filters_json", "created_at", "updated_at"}
        assert expected_cols.issubset(cols), f"Missing smart_albums columns: {expected_cols - cols}"

        conn.execute(
            """
            INSERT INTO smart_albums (id, name, icon, filters_json, created_at, updated_at)
            VALUES ('alb-1', 'Favoritos', '⭐', '{"q":"playa"}', '2024-06-01T00:00:00Z', '2024-06-01T00:00:00Z')
            """
        )
        conn.commit()
    finally:
        conn.close()

    # Re-running migration must preserve existing smart_albums rows
    init_db(db_path)
    conn = open_connection(db_path)
    try:
        row = conn.execute("SELECT id, name, icon, filters_json FROM smart_albums WHERE id = 'alb-1'").fetchone()
        assert row is not None
        assert row["name"] == "Favoritos"
        assert row["icon"] == "⭐"
    finally:
        conn.close()


def test_mod24_02_combined_item_listing_filters_and_pagination(tmp_path: Path) -> None:
    """GET /api/tree supports parameterized combined filters (q, tags, date_from, date_to, orientation, folder)
    with pagination and accurate total count, while preserving unfiltered behavior.
    """
    from photo_organizer.config import OrganizerConfig
    from photo_organizer.main import _LocalAppCore, _make_stdlib_handler

    data_dir = tmp_path / "data"
    cfg = OrganizerConfig(db_path=data_dir / "organizer.db", thumb_cache_dir=data_dir / "thumbs")
    job_id = _seed_media_dataset(cfg.db_path, tmp_path / "src")

    core = _LocalAppCore(cfg)
    core.state["active_job_id"] = job_id
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_stdlib_handler(core))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    try:
        # 1. Unfiltered listing still works
        st, all_data = _http_request("GET", base_url, f"/api/tree?job_id={job_id}&page=1&page_size=2")
        assert st == 200
        assert all_data["total"] == 4
        assert len(all_data["items"]) == 2

        # 2. Text search (q)
        st, q_data = _http_request("GET", base_url, f"/api/tree?job_id={job_id}&q=Playa")
        assert st == 200
        assert q_data["total"] == 2
        assert {it["id"] for it in q_data["items"]} == {"item-1", "item-2"}

        # 3. Tags filter
        st, tag_data = _http_request("GET", base_url, f"/api/tree?job_id={job_id}&tags=familia")
        assert st == 200
        assert tag_data["total"] == 2
        assert {it["id"] for it in tag_data["items"]} == {"item-1", "item-3"}

        # 4. Date range filter (date_from, date_to)
        st, date_data = _http_request(
            "GET",
            base_url,
            f"/api/tree?job_id={job_id}&date_from=2024-06-01&date_to=2024-06-30",
        )
        assert st == 200
        assert date_data["total"] == 3
        assert {it["id"] for it in date_data["items"]} == {"item-1", "item-2", "item-4"}

        # 5. Orientation filter (landscape, portrait, square)
        st, land_data = _http_request("GET", base_url, f"/api/tree?job_id={job_id}&orientation=landscape")
        assert st == 200
        assert land_data["total"] == 2
        assert {it["id"] for it in land_data["items"]} == {"item-1", "item-3"}

        st, port_data = _http_request("GET", base_url, f"/api/tree?job_id={job_id}&orientation=portrait")
        assert st == 200
        assert port_data["total"] == 1
        assert port_data["items"][0]["id"] == "item-2"

        st, sq_data = _http_request("GET", base_url, f"/api/tree?job_id={job_id}&orientation=square")
        assert st == 200
        assert sq_data["total"] == 1
        assert sq_data["items"][0]["id"] == "item-4"

        # 6. Combined filters + folder + pagination
        qs = urllib.parse.urlencode(
            {
                "job_id": job_id,
                "q": "Cancun",
                "tags": "playa",
                "date_from": "2024-06-01",
                "date_to": "2024-06-30",
                "orientation": "landscape",
                "folder": "01_Recuerdos/2024/2024-06-15 - Playa",
                "page": 1,
                "page_size": 1,
            }
        )
        st, comb_data = _http_request("GET", base_url, f"/api/tree?{qs}")
        assert st == 200
        assert comb_data["total"] == 1
        assert len(comb_data["items"]) == 1
        assert comb_data["items"][0]["id"] == "item-1"

        # 7. SQL injection safety via parameterized queries
        inj_qs = urllib.parse.urlencode({"job_id": job_id, "q": "' OR 1=1 --"})
        st, inj_data = _http_request("GET", base_url, f"/api/tree?{inj_qs}")
        assert st == 200
        assert inj_data["total"] == 0
        assert inj_data["items"] == []
    finally:
        server.shutdown()
        server.server_close()


def test_mod24_03_smart_albums_crud_and_dynamic_counts(tmp_path: Path) -> None:
    """CRUD endpoints (/api/smart-albums) persist albums in SQLite and compute dynamic item counts."""
    from photo_organizer.config import OrganizerConfig
    from photo_organizer.db import open_connection
    from photo_organizer.main import _LocalAppCore, _make_stdlib_handler

    data_dir = tmp_path / "data"
    cfg = OrganizerConfig(db_path=data_dir / "organizer.db", thumb_cache_dir=data_dir / "thumbs")
    job_id = _seed_media_dataset(cfg.db_path, tmp_path / "src")

    core = _LocalAppCore(cfg)
    core.state["active_job_id"] = job_id
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_stdlib_handler(core))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    try:
        # List initially empty
        st, initial = _http_request("GET", base_url, "/api/smart-albums")
        assert st == 200
        assert _extract_albums_list(initial) == []

        # Validation error on empty name
        st_bad, _ = _http_request(
            "POST",
            base_url,
            "/api/smart-albums",
            json_body={"name": "   ", "icon": "📷", "filters": {"q": "Playa"}},
        )
        assert st_bad in (400, 422)

        # Create smart album
        st_create, created = _http_request(
            "POST",
            base_url,
            "/api/smart-albums",
            json_body={
                "name": "Playa Horizontal",
                "icon": "🏖️",
                "filters": {"q": "Playa", "orientation": "landscape"},
            },
        )
        assert st_create in (200, 201)
        album_id = created.get("id")
        assert album_id
        assert created["name"] == "Playa Horizontal"
        assert created.get("count") == 1

        # List reflects dynamic count = 1
        st_list, listed = _http_request("GET", base_url, "/api/smart-albums")
        assert st_list == 200
        albums = _extract_albums_list(listed)
        assert len(albums) == 1
        assert albums[0]["id"] == album_id
        assert albums[0]["count"] == 1

        # Insert another matching item directly into DB -> dynamic count updates to 2
        conn = open_connection(cfg.db_path)
        try:
            conn.execute(
                """
                INSERT INTO media_items (
                    id, job_id, source_path, ext, size_bytes, sha256, captured_at,
                    location_label, metadata_json, target_folder, target_filename, export_state
                ) VALUES (?, ?, ?, '.jpg', 15000, 'sha-5', '2024-06-17T12:00:00+00:00',
                          'Cancun, Playa', ?, '01_Recuerdos/2024/2024-06-15 - Playa',
                          '2024-06-17_12-00-00_001.jpg', 'PENDING_EXPORT')
                """,
                (
                    "item-5",
                    job_id,
                    str(tmp_path / "src" / "playa_extra.jpg"),
                    json.dumps({"width": 1600, "height": 900}),
                ),
            )
            conn.commit()
        finally:
            conn.close()

        st_list2, listed2 = _http_request("GET", base_url, "/api/smart-albums")
        assert st_list2 == 200
        albums2 = _extract_albums_list(listed2)
        assert albums2[0]["count"] == 2

        # Update smart album
        st_upd, updated = _http_request(
            "PUT",
            base_url,
            f"/api/smart-albums/{album_id}",
            json_body={
                "name": "Familia 2024",
                "icon": "👨\u200d👩\u200d👧",
                "filters": {"tags": "familia"},
            },
        )
        assert st_upd == 200
        assert updated["name"] == "Familia 2024"
        assert updated.get("count") == 2

        # Delete smart album
        st_del, _ = _http_request("DELETE", base_url, f"/api/smart-albums/{album_id}")
        assert st_del in (200, 204)

        st_after, after_list = _http_request("GET", base_url, "/api/smart-albums")
        assert st_after == 200
        assert _extract_albums_list(after_list) == []

        # Deleting missing album returns 404
        st_missing, _ = _http_request("DELETE", base_url, f"/api/smart-albums/{album_id}")
        assert st_missing == 404
    finally:
        server.shutdown()
        server.server_close()


def test_mod24_04_ui_filter_bar_smart_albums_and_e2e_flow(tmp_path: Path) -> None:
    """Modern web UI exposes debounced filter bar, selectable chips, 'Guardar como álbum inteligente',
    sidebar smart albums with dynamic counters, and supports full create -> filter -> delete E2E flow.
    """
    from photo_organizer.config import OrganizerConfig
    from photo_organizer.main import _LocalAppCore, _make_stdlib_handler

    html = _read_static("index.html")
    js = _read_static("app.js")
    css = _read_static("styles.css")

    # 1. Existing workspace IDs remain intact
    for preserved_id in (
        "folder-list",
        "current-folder-title",
        "btn-prev-page",
        "page-info",
        "btn-next-page",
        "items-grid",
    ):
        assert f'id="{preserved_id}"' in html, f"Missing preserved ID: {preserved_id}"

    # 2. UI filter bar, selectable chips, Save as smart album button, and sidebar section
    assert "Guardar como álbum inteligente" in html
    assert re.search(r'id=["\'][^"\']*filter|smart-album', html, re.IGNORECASE)
    assert re.search(r"orientation|orientaci[oó]n", html, re.IGNORECASE)
    assert re.search(r"date_from|fecha|chip", html, re.IGNORECASE)
    assert re.search(r"[Áá]lbumes inteligentes|smart-albums", html, re.IGNORECASE)

    # 3. JS debounce, filter params, and smart-albums API integration
    assert re.search(r"setTimeout|debounce", js, re.IGNORECASE)
    assert "/api/smart-albums" in js
    for param in ("date_from", "date_to", "orientation", "tags"):
        assert param in js, f"Expected filter parameter '{param}' in app.js"

    # 4. CSS styling for filter bar, chips, and smart albums
    assert re.search(r"chip|filter-bar|smart-album", css, re.IGNORECASE)

    # 5. End-to-end create -> filter -> delete workflow via HTTP API
    data_dir = tmp_path / "data"
    cfg = OrganizerConfig(db_path=data_dir / "organizer.db", thumb_cache_dir=data_dir / "thumbs")
    job_id = _seed_media_dataset(cfg.db_path, tmp_path / "src")

    core = _LocalAppCore(cfg)
    core.state["active_job_id"] = job_id
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_stdlib_handler(core))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    try:
        # Step A: Create smart album
        st_c, created = _http_request(
            "POST",
            base_url,
            "/api/smart-albums",
            json_body={
                "name": "Navidad 2024",
                "icon": "🎄",
                "filters": {"q": "Navidad", "date_from": "2024-12-01", "date_to": "2024-12-31"},
            },
        )
        assert st_c in (200, 201)
        album_id = created["id"]

        # Step B: Filter items using the smart album's filters
        filters = created.get("filters") or json.loads(created.get("filters_json", "{}"))
        qs = urllib.parse.urlencode({"job_id": job_id, **filters})
        st_f, filtered = _http_request("GET", base_url, f"/api/tree?{qs}")
        assert st_f == 200
        assert filtered["total"] == 1
        assert filtered["items"][0]["id"] == "item-3"

        # Step C: Verify sidebar list count matches filtered total
        st_l, listed = _http_request("GET", base_url, "/api/smart-albums")
        assert st_l == 200
        albums = _extract_albums_list(listed)
        assert len(albums) == 1
        assert albums[0]["count"] == filtered["total"]

        # Step D: Delete smart album
        st_d, _ = _http_request("DELETE", base_url, f"/api/smart-albums/{album_id}")
        assert st_d in (200, 204)

        st_l2, listed2 = _http_request("GET", base_url, "/api/smart-albums")
        assert st_l2 == 200
        assert _extract_albums_list(listed2) == []
    finally:
        server.shutdown()
        server.server_close()
