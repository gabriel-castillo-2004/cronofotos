"""Tests for unified 4-root taxonomy and SQLite tree iteration (rename, merge, split, recluster)."""

from __future__ import annotations

import http.server
import json
import threading
import urllib.request
from pathlib import Path
from typing import Any

from photo_organizer.clustering import ClusterItem, cluster_and_stage_items
from photo_organizer.config import OrganizerConfig
from photo_organizer.db import init_db, open_connection
from photo_organizer.main import _LocalAppCore, _make_stdlib_handler


def _post_json(base_url: str, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5.0) as resp:
        return int(resp.status), json.loads(resp.read().decode("utf-8"))


def test_unified_four_root_taxonomy() -> None:
    items = [
        ClusterItem(
            id="mem_gps",
            source_path="/src/IMG_0001.JPG",
            ext=".jpg",
            sha256="h1",
            is_duplicate=False,
            captured_at="2024-09-01T12:00:00",
            latitude=17.0732,
            longitude=-96.7266,
            has_camera_exif=True,
            file_size=2_000_000,
        ),
        ClusterItem(
            id="mem_nogps",
            source_path="/src/IMG_0002.JPG",
            ext=".jpg",
            sha256="h2",
            is_duplicate=False,
            captured_at="2024-10-05T15:00:00",
            latitude=None,
            longitude=None,
            has_camera_exif=True,
            file_size=2_000_000,
        ),
        ClusterItem(
            id="cap_png",
            source_path="/src/Screenshot_20240601.png",
            ext=".png",
            sha256="h3",
            is_duplicate=False,
            captured_at="2024-06-01T10:00:00",
            latitude=None,
            longitude=None,
            has_camera_exif=False,
            file_size=500_000,
        ),
        ClusterItem(
            id="social_wa",
            source_path="/src/IMG-20240501-WA0001.jpg",
            ext=".jpg",
            sha256="h4",
            is_duplicate=False,
            captured_at="2024-05-01T10:00:00",
            latitude=None,
            longitude=None,
            has_camera_exif=False,
            file_size=120_000,
        ),
        ClusterItem(
            id="undated_1",
            source_path="/src/unknown.jpg",
            ext=".jpg",
            sha256="h5",
            is_duplicate=False,
            captured_at=None,
            latitude=None,
            longitude=None,
            has_camera_exif=True,
            file_size=500_000,
        ),
    ]
    staged = cluster_and_stage_items(items, time_gap_hours=24.0)
    assert staged["mem_gps"]["target_folder"] == "01_Recuerdos/2024/2024-09 - Oaxaca"
    assert staged["mem_nogps"]["target_folder"] == "01_Recuerdos/2024/2024-10"
    assert staged["cap_png"]["target_folder"] == "02_Capturas_y_Documentos/2024"
    assert staged["social_wa"]["target_folder"] == "03_Redes_y_Descargas/2024"
    assert staged["undated_1"]["target_folder"] == "_Revision_Manual"


def test_tree_rename_merge_split_and_recluster_preserve_manual(tmp_path: Path) -> None:
    db_path = tmp_path / "organizer.db"
    init_db(db_path)
    conn = open_connection(db_path)
    job_id = "job-tree-1"
    with conn:
        conn.execute(
            """
            INSERT INTO jobs (id, source_dir, dest_dir, status, stage, created_at, updated_at)
            VALUES (?, ?, ?, 'done', 'done', datetime('now'), datetime('now'))
            """,
            (job_id, str(tmp_path / "src"), str(tmp_path / "dst")),
        )
        rows = [
            (
                "i1",
                "/src/IMG_1.JPG",
                ".jpg",
                1500000,
                "s1",
                "2024-08-01T10:00:00",
                "01_Recuerdos/2024/2024-08",
                "a.jpg",
            ),
            (
                "i2",
                "/src/IMG_2.JPG",
                ".jpg",
                1500000,
                "s2",
                "2024-08-02T11:00:00",
                "01_Recuerdos/2024/2024-08",
                "b.jpg",
            ),
            (
                "i3",
                "/src/IMG_3.JPG",
                ".jpg",
                1500000,
                "s3",
                "2024-09-01T10:00:00",
                "01_Recuerdos/2024/2024-09",
                "c.jpg",
            ),
            (
                "i4",
                "/src/Screenshot_1.png",
                ".png",
                300000,
                "s4",
                "2024-09-02T10:00:00",
                "01_Recuerdos/2024/2024-09",
                "d.png",
            ),
        ]
        meta_cam = json.dumps({"Make": "Canon", "Model": "R6"})
        for iid, sp, ext, sz, sha, cap, tf, fn in rows:
            conn.execute(
                """
                INSERT INTO media_items
                    (id, job_id, source_path, ext, size_bytes, sha256, captured_at,
                     metadata_json, target_folder, target_filename)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (iid, job_id, sp, ext, sz, sha, cap, meta_cam if ext == ".jpg" else "{}", tf, fn),
            )
    conn.close()

    core = _LocalAppCore(OrganizerConfig(db_path=db_path, thumb_cache_dir=tmp_path / "thumbs"))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_stdlib_handler(core))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        # 1. Rename
        st, r_ren = _post_json(
            base_url,
            "/api/tree/rename",
            {
                "job_id": job_id,
                "old_folder": "01_Recuerdos/2024/2024-08",
                "new_folder": "01_Recuerdos/2024/Viaje_Agosto",
            },
        )
        assert st == 200
        assert r_ren["updated"] == 2

        # 2. Split by day
        st, r_spl = _post_json(
            base_url,
            "/api/tree/split",
            {"job_id": job_id, "folder": "01_Recuerdos/2024/Viaje_Agosto", "mode": "day"},
        )
        assert st == 200
        assert r_spl["created_folders"] == [
            "01_Recuerdos/2024/Viaje_Agosto/2024-08-01",
            "01_Recuerdos/2024/Viaje_Agosto/2024-08-02",
        ]

        # 3. Merge back
        st, r_mrg = _post_json(
            base_url,
            "/api/tree/merge",
            {
                "job_id": job_id,
                "from_folders": [
                    "01_Recuerdos/2024/Viaje_Agosto/2024-08-01",
                    "01_Recuerdos/2024/Viaje_Agosto/2024-08-02",
                ],
                "to_folder": "01_Recuerdos/2024/Viaje_Agosto_Unido",
            },
        )
        assert st == 200
        assert r_mrg["updated"] == 2

        # 4. Recluster with preserve_manual=True
        st, r_rec = _post_json(
            base_url,
            "/api/tree/recluster",
            {"job_id": job_id, "time_gap_hours": 24.0, "separate_captures": True, "preserve_manual": True},
        )
        assert st == 200
        assert r_rec["preserved_manual"] == 2
        assert r_rec["reclustered"] == 2
    finally:
        server.shutdown()
        server.server_close()

    conn2 = open_connection(db_path)
    folders = {
        r["id"]: r["target_folder"] for r in conn2.execute("SELECT id, target_folder FROM media_items").fetchall()
    }
    conn2.close()
    assert folders["i1"] == "01_Recuerdos/2024/Viaje_Agosto_Unido"
    assert folders["i2"] == "01_Recuerdos/2024/Viaje_Agosto_Unido"
    assert folders["i3"] == "01_Recuerdos/2024/2024-09"
    assert folders["i4"] == "02_Capturas_y_Documentos/2024"
