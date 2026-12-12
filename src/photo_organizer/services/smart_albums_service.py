"""Smart albums CRUD and SQLite tree/filter query service."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from photo_organizer.db import open_connection


class ApiError(Exception):
    """HTTP error raised by shared service/route handlers."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def normalize_smart_filters(raw: dict[str, Any] | None) -> dict[str, str]:
    """Normalize smart-album filter dictionary to non-empty string values."""
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, str] = {}
    for key in ("q", "tags", "date_from", "date_to", "orientation", "folder"):
        val = raw.get(key)
        if val is None:
            continue
        text = ",".join(str(v).strip() for v in val if str(v).strip()) if isinstance(val, list) else str(val).strip()
        if text:
            cleaned[key] = text
    return cleaned


def _add_orientation_clause(clauses: list[str], orientation: str) -> None:
    ori = orientation.strip().lower()
    w_expr = "CAST(json_extract(metadata_json, '$.width') AS REAL)"
    h_expr = "CAST(json_extract(metadata_json, '$.height') AS REAL)"
    if ori == "landscape":
        clauses.append(f"json_valid(metadata_json) = 1 AND {w_expr} > {h_expr} AND {h_expr} > 0")
    elif ori == "portrait":
        clauses.append(f"json_valid(metadata_json) = 1 AND {h_expr} > {w_expr} AND {w_expr} > 0")
    elif ori == "square":
        clauses.append(f"json_valid(metadata_json) = 1 AND {w_expr} = {h_expr} AND {w_expr} > 0")


def build_media_filter_clause(
    job_id: str,
    *,
    folder: str | None = None,
    q: str | None = None,
    tags: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    orientation: str | None = None,
) -> tuple[str, list[Any]]:
    """Build parameterized SQLite WHERE clause for tree & smart-album filtering."""
    clauses: list[str] = ["job_id = ?"]
    params: list[Any] = [job_id]
    if folder and folder.strip():
        clauses.append("target_folder = ?")
        params.append(folder.strip())
    if q and q.strip():
        esc = q.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pat = f"%{esc}%"
        clauses.append(
            "(LOWER(COALESCE(target_filename, '')) LIKE ? ESCAPE '\\' OR "
            "LOWER(COALESCE(target_folder, '')) LIKE ? ESCAPE '\\' OR "
            "LOWER(COALESCE(location_label, '')) LIKE ? ESCAPE '\\' OR "
            "LOWER(COALESCE(source_path, '')) LIKE ? ESCAPE '\\' OR "
            "LOWER(COALESCE(metadata_json, '')) LIKE ? ESCAPE '\\')"
        )
        params.extend([pat] * 5)
    if tags and tags.strip():
        for tag in (t.strip().lower() for t in tags.split(",") if t.strip()):
            clauses.append(
                "json_valid(metadata_json) = 1 AND EXISTS ("
                "SELECT 1 FROM json_each(COALESCE(json_extract(metadata_json, '$.tags'), '[]')) "
                "WHERE LOWER(CAST(value AS TEXT)) = ?)"
            )
            params.append(tag)
    if date_from and date_from.strip():
        clauses.append("captured_at IS NOT NULL AND substr(captured_at, 1, 10) >= ?")
        params.append(date_from.strip()[:10])
    if date_to and date_to.strip():
        clauses.append("captured_at IS NOT NULL AND substr(captured_at, 1, 10) <= ?")
        params.append(date_to.strip()[:10])
    if orientation and orientation.strip():
        _add_orientation_clause(clauses, orientation)
    return " AND ".join(clauses), params


def count_filtered_items(conn: Any, job_id: str | None, filters: dict[str, Any]) -> int:
    """Count media_items matching smart-album filters."""
    if not job_id:
        return 0
    where_sql, params = build_media_filter_clause(
        job_id,
        folder=filters.get("folder"),
        q=filters.get("q"),
        tags=filters.get("tags"),
        date_from=filters.get("date_from"),
        date_to=filters.get("date_to"),
        orientation=filters.get("orientation"),
    )
    row = conn.execute(f"SELECT COUNT(*) AS cnt FROM media_items WHERE {where_sql}", tuple(params)).fetchone()
    return int(row["cnt"]) if row else 0


def query_tree(
    db_path: Path,
    jid: str | None,
    *,
    folder: str | None = None,
    page: int = 1,
    page_size: int = 50,
    q: str | None = None,
    tags: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    orientation: str | None = None,
) -> dict[str, Any]:
    """Query folder counts and paginated media_items for /api/tree."""
    if not jid:
        return {"job_id": None, "folders": [], "items": [], "page": page, "total": 0}
    page, page_size = max(1, page), max(1, min(200, page_size))
    offset = (page - 1) * page_size
    conn = open_connection(db_path)
    try:
        folder_rows = conn.execute(
            "SELECT target_folder AS folder, COUNT(*) AS count FROM media_items "
            "WHERE job_id = ? GROUP BY target_folder ORDER BY target_folder ASC",
            (jid,),
        ).fetchall()
        counts = {str(r["folder"]): int(r["count"]) for r in folder_rows}
        for cr in conn.execute("SELECT folder FROM custom_folders WHERE job_id = ?", (jid,)).fetchall():
            counts.setdefault(str(cr["folder"]), 0)
        folders = [{"folder": name, "count": counts[name]} for name in sorted(counts.keys())]

        where_sql, params = build_media_filter_clause(
            jid, folder=folder, q=q, tags=tags, date_from=date_from, date_to=date_to, orientation=orientation
        )
        cnt_row = conn.execute(f"SELECT COUNT(*) AS cnt FROM media_items WHERE {where_sql}", tuple(params)).fetchone()
        order_sql = "target_filename ASC" if folder else "target_folder ASC, target_filename ASC"
        item_rows = conn.execute(
            f"SELECT id, target_folder, target_filename, captured_at, location_label, "
            f"is_duplicate, is_placeholder, export_state, route_reason "
            f"FROM media_items WHERE {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
            tuple([*params, page_size, offset]),
        ).fetchall()
    finally:
        conn.close()
    return {
        "job_id": jid,
        "folders": folders,
        "items": [dict(r) for r in item_rows],
        "page": page,
        "page_size": page_size,
        "total": int(cnt_row["cnt"]) if cnt_row else 0,
    }


def _serialize_smart_album(conn: Any, row: Any, job_id: str | None) -> dict[str, Any]:
    try:
        filters = json.loads(row["filters_json"] or "{}")
        if not isinstance(filters, dict):
            filters = {}
    except Exception:
        filters = {}
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "icon": str(row["icon"] or "📁"),
        "filters_json": str(row["filters_json"] or "{}"),
        "filters": filters,
        "count": count_filtered_items(conn, job_id, filters),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def _parse_filters_from_body(body: dict[str, Any]) -> str:
    raw = body.get("filters")
    if raw is None and isinstance(body.get("filters_json"), str):
        try:
            raw = json.loads(body["filters_json"])
        except json.JSONDecodeError as exc:
            raise ApiError(400, f"filters_json inválido: {exc}") from exc
    return json.dumps(normalize_smart_filters(raw), ensure_ascii=False)


def list_smart_albums(db_path: Path, job_id: str | None) -> dict[str, Any]:
    """Return all saved smart albums with live item counts."""
    conn = open_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT id, name, icon, filters_json, created_at, updated_at "
            "FROM smart_albums ORDER BY created_at ASC, name ASC"
        ).fetchall()
        return {"albums": [_serialize_smart_album(conn, r, job_id) for r in rows]}
    finally:
        conn.close()


def create_smart_album(db_path: Path, body: dict[str, Any], job_id: str | None) -> dict[str, Any]:
    """Validate and insert a new smart album."""
    name = str(body.get("name") or "").strip()
    if not name:
        raise ApiError(400, "El nombre del álbum inteligente es obligatorio")
    icon = str(body.get("icon") or "📁").strip() or "📁"
    filters_json = _parse_filters_from_body(body)
    album_id = f"sa-{uuid.uuid4().hex[:12]}"
    now = datetime.now(timezone.utc).isoformat()
    conn = open_connection(db_path)
    try:
        with conn:
            conn.execute(
                "INSERT INTO smart_albums (id, name, icon, filters_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (album_id, name, icon, filters_json, now, now),
            )
        row = conn.execute(
            "SELECT id, name, icon, filters_json, created_at, updated_at FROM smart_albums WHERE id = ?", (album_id,)
        ).fetchone()
        return _serialize_smart_album(conn, row, job_id)
    finally:
        conn.close()


def update_smart_album(db_path: Path, album_id: str, body: dict[str, Any], job_id: str | None) -> dict[str, Any]:
    """Update an existing smart album's name, icon, or filters."""
    conn = open_connection(db_path)
    try:
        existing = conn.execute(
            "SELECT id, name, icon, filters_json, created_at, updated_at FROM smart_albums WHERE id = ?", (album_id,)
        ).fetchone()
        if not existing:
            raise ApiError(404, "Álbum inteligente no encontrado")
        name = str(existing["name"])
        if "name" in body:
            name = str(body.get("name") or "").strip()
            if not name:
                raise ApiError(400, "El nombre del álbum inteligente es obligatorio")
        icon = str(body.get("icon") or "📁").strip() or "📁" if "icon" in body else str(existing["icon"] or "📁")
        filters_json = (
            _parse_filters_from_body(body)
            if ("filters" in body or "filters_json" in body)
            else str(existing["filters_json"] or "{}")
        )
        now = datetime.now(timezone.utc).isoformat()
        with conn:
            conn.execute(
                "UPDATE smart_albums SET name = ?, icon = ?, filters_json = ?, updated_at = ? WHERE id = ?",
                (name, icon, filters_json, now, album_id),
            )
        row = conn.execute(
            "SELECT id, name, icon, filters_json, created_at, updated_at FROM smart_albums WHERE id = ?", (album_id,)
        ).fetchone()
        return _serialize_smart_album(conn, row, job_id)
    finally:
        conn.close()


def delete_smart_album(db_path: Path, album_id: str) -> dict[str, Any]:
    """Delete a smart album by ID."""
    conn = open_connection(db_path)
    try:
        with conn:
            cur = conn.execute("DELETE FROM smart_albums WHERE id = ?", (album_id,))
        if cur.rowcount == 0:
            raise ApiError(404, "Álbum inteligente no encontrado")
        return {"deleted": True, "id": album_id}
    finally:
        conn.close()
