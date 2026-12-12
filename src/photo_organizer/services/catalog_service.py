"""Master multimedia catalog (_CATALOGO_MULTIMEDIA.md / .json) and folder-snap helpers."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from photo_organizer.config import VIDEO_EXTENSIONS
from photo_organizer.db import open_connection

CATALOG_MD_FILENAME = "_CATALOGO_MULTIMEDIA.md"
CATALOG_JSON_FILENAME = "_CATALOGO_MULTIMEDIA.json"


def _normalize_exported_folder(folder: str) -> str:
    """Align catalog folder paths with the physical exporter layout."""
    norm = folder.replace("\\", "/").strip("/")
    if norm.startswith("01_Recuerdos/"):
        return norm[len("01_Recuerdos/") :]
    return norm


def _atomic_write_text(path: Path, content: str) -> None:
    tmp = path.with_suffix(f"{path.suffix}.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def _load_folder_descriptions(conn: Any) -> dict[str, dict[str, Any]]:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='folder_descriptions'"
    ).fetchone()
    if not exists:
        return {}
    try:
        rows = conn.execute("SELECT folder_path, title, summary, keywords_json FROM folder_descriptions").fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            try:
                kws = json.loads(r["keywords_json"] or "[]")
            except json.JSONDecodeError:
                kws = []
            out[_normalize_exported_folder(str(r["folder_path"]))] = {
                "title": str(r["title"] or ""),
                "summary": str(r["summary"] or ""),
                "keywords": [str(k).strip() for k in kws if str(k).strip()] if isinstance(kws, list) else [],
            }
        return out
    except Exception:
        return {}


def _extract_tags_from_meta(raw_meta: str | None) -> list[str]:
    if not raw_meta:
        return []
    try:
        meta = json.loads(raw_meta)
    except json.JSONDecodeError:
        return []
    if not isinstance(meta, dict):
        return []
    tags: list[str] = []
    for key in ("tags", "Keywords", "Subject", "people"):
        val = meta.get(key)
        if isinstance(val, list):
            tags.extend(str(x).strip() for x in val if str(x).strip())
        elif isinstance(val, str) and val.strip():
            tags.extend(t.strip() for t in val.split(",") if t.strip())
    return tags


def _build_folder_entries(
    rows: list[Any],
    descriptions: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    by_folder: dict[str, dict[str, Any]] = {}
    totals = {"photos": 0, "videos": 0, "bytes": 0}
    for r in rows:
        tf = _normalize_exported_folder(str(r["target_folder"]))
        entry = by_folder.setdefault(
            tf,
            {
                "target_folder": tf,
                "photos_count": 0,
                "videos_count": 0,
                "total_bytes": 0,
                "dates": [],
                "locations": set(),
                "tags": set(),
            },
        )
        is_vid = str(r["ext"] or "").lower() in VIDEO_EXTENSIONS
        if is_vid:
            entry["videos_count"] += 1
            totals["videos"] += 1
        else:
            entry["photos_count"] += 1
            totals["photos"] += 1
        sz = int(r["size_bytes"] or 0)
        entry["total_bytes"] += sz
        totals["bytes"] += sz
        if r["captured_at"]:
            entry["dates"].append(str(r["captured_at"])[:10])
        if r["location_label"]:
            entry["locations"].add(str(r["location_label"]))
        for tag in _extract_tags_from_meta(r["metadata_json"]):
            entry["tags"].add(tag)

    folders_out: list[dict[str, Any]] = []
    for tf in sorted(by_folder.keys()):
        raw = by_folder[tf]
        dates = sorted(raw["dates"])
        locs = sorted(raw["locations"])
        fd = descriptions.get(tf) or {}
        tags = sorted(raw["tags"] | set(fd.get("keywords") or []))
        start_d, end_d = (dates[0], dates[-1]) if dates else (None, None)
        desc = fd.get("summary") or (
            f"Carpeta {tf.split('/')[-1]} ({raw['photos_count']} fotos, {raw['videos_count']} videos"
            + (f", en {', '.join(locs)}" if locs else "")
            + ")."
        )
        folders_out.append(
            {
                "target_folder": tf,
                "start_date": start_d,
                "end_date": end_d,
                "locations": locs,
                "photos_count": raw["photos_count"],
                "videos_count": raw["videos_count"],
                "total_bytes": raw["total_bytes"],
                "total_mb": round(raw["total_bytes"] / (1024 * 1024), 2),
                "tags": tags,
                "description": desc,
            }
        )
    folders_out.sort(key=lambda x: (x["start_date"] or "9999-99-99", x["target_folder"]))
    return folders_out, totals


def _render_markdown(
    folders: list[dict[str, Any]],
    totals: dict[str, int],
    updated_at: str,
) -> str:
    total_mb = round(totals["bytes"] / (1024 * 1024), 2)
    lines = [
        "# Catálogo Multimedia — CronoFotos",
        "",
        f"- **Actualizado:** {updated_at}",
        f"- **Carpetas activas:** {len(folders)}",
        f"- **Total fotos:** {totals['photos']}",
        f"- **Total videos:** {totals['videos']}",
        f"- **Peso total:** {total_mb} MB",
        "",
        "## Carpetas (orden cronológico)",
        "",
    ]
    for f in folders:
        drange = f"{f['start_date']} .. {f['end_date']}" if f["start_date"] else "Sin fecha"
        locs = ", ".join(f["locations"]) if f["locations"] else "—"
        tags = ", ".join(f["tags"]) if f["tags"] else "—"
        lines.extend(
            [
                f"### `{f['target_folder']}`",
                f"- **Fechas:** {drange}",
                f"- **Ubicaciones:** {locs}",
                f"- **Contenido:** {f['photos_count']} fotos · {f['videos_count']} videos ({f['total_mb']} MB)",
                f"- **Personas / Etiquetas:** {tags}",
                f"- **Resumen:** {f['description']}",
                "",
            ]
        )
    return "\n".join(lines)


def generate_master_catalog(
    db_path: Path,
    dest_dir: Path,
    job_id: str | None = None,
) -> dict[str, Any]:
    """Write _CATALOGO_MULTIMEDIA.md and _CATALOGO_MULTIMEDIA.json in dest_dir."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    conn = open_connection(db_path)
    try:
        descriptions = _load_folder_descriptions(conn)
        rows = conn.execute(
            "SELECT target_folder, ext, size_bytes, captured_at, location_label, metadata_json "
            "FROM media_items WHERE export_state IN ('EXPORTED', 'VERIFIED') "
            "AND is_duplicate = 0 AND target_folder NOT LIKE '_Omitidos%' "
            "AND target_folder NOT LIKE '_Duplicados%' "
            + ("AND job_id IN (SELECT id FROM jobs WHERE dest_dir = ? OR id = ?)" if job_id else ""),
            (str(dest_dir), job_id) if job_id else (),
        ).fetchall()
    finally:
        conn.close()

    folders, totals = _build_folder_entries(rows, descriptions)
    now_iso = datetime.now(timezone.utc).isoformat()
    payload = {
        "updated_at": now_iso,
        "dest_dir": str(dest_dir),
        "total_folders": len(folders),
        "total_photos": totals["photos"],
        "total_videos": totals["videos"],
        "total_bytes": totals["bytes"],
        "folders": folders,
    }
    md_path = dest_dir / CATALOG_MD_FILENAME
    json_path = dest_dir / CATALOG_JSON_FILENAME
    _atomic_write_text(json_path, json.dumps(payload, ensure_ascii=False, indent=2))
    _atomic_write_text(md_path, _render_markdown(folders, totals, now_iso))
    return {"md_path": str(md_path), "json_path": str(json_path), "folders_count": len(folders)}


def load_exported_folder_hints(db_path: Path, dest_dir: Path) -> list[dict[str, Any]]:
    """Load already-exported folder metadata from SQLite or _CATALOGO_MULTIMEDIA.json."""
    hints: list[dict[str, Any]] = []
    if db_path.is_file():
        conn = open_connection(db_path)
        try:
            rows = conn.execute(
                "SELECT DISTINCT target_folder, substr(captured_at, 1, 7) AS ym, location_label "
                "FROM media_items WHERE export_state IN ('EXPORTED', 'VERIFIED') "
                "AND is_duplicate = 0 AND target_folder LIKE '01_Recuerdos/%'"
            ).fetchall()
            for r in rows:
                hints.append(
                    {
                        "target_folder": str(r["target_folder"]),
                        "ym": str(r["ym"] or ""),
                        "locations": [str(r["location_label"])] if r["location_label"] else [],
                    }
                )
        finally:
            conn.close()
    cat_json = dest_dir / CATALOG_JSON_FILENAME
    if cat_json.is_file():
        try:
            data = json.loads(cat_json.read_text(encoding="utf-8"))
            for f in data.get("folders", []):
                tf = str(f.get("target_folder") or "")
                if tf.startswith("01_Recuerdos/"):
                    sd = str(f.get("start_date") or "")
                    hints.append({"target_folder": tf, "ym": sd[:7], "locations": list(f.get("locations") or [])})
        except (OSError, json.JSONDecodeError):
            pass
    return hints


def snap_to_existing_folder(
    target_folder: str,
    location_label: str | None,
    captured_at: str | None,
    existing_hints: list[dict[str, Any]],
) -> str:
    """Snap a new-wave 01_Recuerdos folder to an existing EXPORTED folder matching month+location."""
    if not target_folder.startswith("01_Recuerdos/") or not existing_hints:
        return target_folder
    ym = str(captured_at or "")[:7]
    if not ym and len(parts := target_folder.split("/")) >= 3:
        ym = parts[2].split(" - ")[0][:7]
    loc = (location_label or "").strip().lower()
    if not ym or not loc or loc.startswith("gps "):
        return target_folder
    for hint in existing_hints:
        hint_locs = [str(x).strip().lower() for x in hint.get("locations", [])]
        if hint.get("ym") == ym and loc in hint_locs:
            return str(hint["target_folder"])
    return target_folder
