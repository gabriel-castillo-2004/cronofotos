"""Visual AI enrichment of 01_Recuerdos folder names and catalog descriptions."""

from __future__ import annotations

import json
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from photo_organizer.adapters.ai_agy_client import (
    DEFAULT_AGY_MODEL,
    clean_label,
    invoke_agy_json,
    resolve_agy_binary,
)
from photo_organizer.adapters.ai_people_context import load_people_labels, prepare_temp_thumb
from photo_organizer.config import VIDEO_EXTENSIONS
from photo_organizer.db import open_connection, recompute_filenames
from photo_organizer.domain.taxonomy import is_generic_export_name
from photo_organizer.thumbnails import ThumbnailCache


def select_representative_thumbs(
    thumbs: ThumbnailCache,
    items: list[Any],
    *,
    min_count: int = 3,
    max_count: int = 6,
) -> list[Path]:
    """Select 3-6 representative thumbnails distributed across start, middle, and end."""
    imgs = [it for it in items if str(it["ext"] or "").lower() not in VIDEO_EXTENSIONS]
    pool = imgs if imgs else list(items)
    if not pool:
        return []
    target_n = min(len(pool), max(min_count, min(max_count, len(pool))))
    if len(pool) <= target_n:
        chosen_idxs = list(range(len(pool)))
    else:
        step = (len(pool) - 1) / max(1, target_n - 1)
        chosen_idxs = sorted({min(len(pool) - 1, round(i * step)) for i in range(target_n)})

    out: list[Path] = []
    for idx in chosen_idxs:
        it = pool[idx]
        p = thumbs.get_or_create_resized(str(it["id"]), Path(str(it["source_path"])), sha256=it["sha256"], max_dim=320)
        if p.is_file():
            out.append(p)
    return out


def _heuristic_enrichment(
    folder: str,
    locs: list[str],
    tags: list[str],
    start_d: str | None,
    end_d: str | None,
    count: int,
) -> dict[str, Any]:
    parts = folder.split("/")
    suffix = parts[2].split(" - ", 1)[1].strip() if len(parts) >= 3 and " - " in parts[2] else ""
    loc = next((x for x in locs if x and not x.startswith("GPS ") and not is_generic_export_name(x)), "")
    title = suffix if (suffix and not is_generic_export_name(suffix)) else (loc or "Momentos")
    drange = f"{start_d} a {end_d}" if start_d and end_d and start_d != end_d else (start_d or "sin fecha")
    place_txt = f" en {loc}" if loc else ""
    summary = f"Colección de {count} archivos ({drange}){place_txt}."
    kws = sorted({k for k in [*tags, *([loc] if loc else []), title] if k and not is_generic_export_name(k)})
    return {"title": title, "summary": summary, "keywords": kws[:8]}


def _query_ai_for_folder(
    folder: str,
    thumb_paths: list[Path],
    locs: list[str],
    tags: list[str],
    start_d: str | None,
    end_d: str | None,
    count: int,
    *,
    cli_cmd: str,
    model: str,
    people_dir: Path | str | None,
) -> dict[str, Any]:
    fallback = _heuristic_enrichment(folder, locs, tags, start_d, end_d, count)
    resolved_bin, _is_std = resolve_agy_binary(cli_cmd)
    if resolved_bin is None or not thumb_paths:
        return fallback

    tmp_dir = tempfile.mkdtemp(prefix="agy_enrich_")
    try:
        tmp_root = Path(tmp_dir)
        for idx, src_p in enumerate(thumb_paths[:6], start=1):
            prepare_temp_thumb(src_p, tmp_root / f"sample_{idx}.jpg", max_dim=320)
        people_labels = load_people_labels(people_dir)
        people_hint = f" Personas de referencia: {', '.join(people_labels)}." if people_labels else ""
        prompt = (
            "Analiza estas miniaturas representativas y metadatos de una carpeta de fotos. "
            f"Fechas: {start_d or '?'} a {end_d or '?'}; Ubicación GPS: {', '.join(locs) or 'desconocida'}; "
            f"Etiquetas: {', '.join(tags) or 'ninguna'}.{people_hint} "
            "Responde ÚNICAMENTE con JSON válido: "
            '{"title": "Evento o Lugar Corto", "summary": "Resumen breve en 1-2 frases.", '
            '"keywords": ["palabra1", "palabra2"]}. Nunca uses Google Fotos ni Takeout.'
        )
        argv = [resolved_bin, "-m", model, "--add-dir", str(tmp_root), "-p", prompt]
        parsed, _err, _q = invoke_agy_json(argv, timeout=45.0)
        if not isinstance(parsed, dict):
            return fallback
        title = clean_label(str(parsed.get("title") or ""))
        if not title or is_generic_export_name(title):
            title = fallback["title"]
        summary = str(parsed.get("summary") or "").strip() or fallback["summary"]
        raw_kws = parsed.get("keywords")
        kws = (
            [str(k).strip() for k in raw_kws if str(k).strip() and not is_generic_export_name(str(k))]
            if isinstance(raw_kws, list)
            else fallback["keywords"]
        )
        return {"title": title, "summary": summary, "keywords": kws or fallback["keywords"]}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _compute_target_folder(old_folder: str, new_title: str, is_manual: bool, preserve_manual: bool) -> str:
    if preserve_manual and is_manual:
        return old_folder
    parts = old_folder.split("/")
    if len(parts) < 3 or parts[0] != "01_Recuerdos":
        return old_folder
    ym_prefix = parts[2].split(" - ")[0]
    safe_title = "".join("_" if c in '<>:"/\\|?*' else c for c in new_title).strip()
    if not safe_title or is_generic_export_name(safe_title):
        return f"01_Recuerdos/{parts[1]}/{ym_prefix}"
    return f"01_Recuerdos/{parts[1]}/{ym_prefix} - {safe_title}"


def enrich_job_catalog_and_folders(
    db_path: Path,
    thumbs: ThumbnailCache,
    job_id: str,
    *,
    cli_cmd: str = "agy",
    model: str = DEFAULT_AGY_MODEL,
    people_dir: Path | str | None = None,
    preserve_manual: bool = True,
) -> dict[str, Any]:
    """Sample 3-6 thumbnails per 01_Recuerdos folder, enrich names, and persist folder_descriptions."""
    conn = open_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT id, source_path, ext, sha256, captured_at, location_label, target_folder, "
            "is_manual_folder, metadata_json FROM media_items "
            "WHERE job_id = ? AND is_duplicate = 0 "
            "AND export_state IN ('PENDING_EXPORT', 'EXPORTED', 'VERIFIED') "
            "AND target_folder LIKE '01_Recuerdos/%' "
            "ORDER BY target_folder ASC, COALESCE(captured_at, '') ASC, source_path ASC",
            (job_id,),
        ).fetchall()
    finally:
        conn.close()

    by_folder: dict[str, list[Any]] = {}
    for r in rows:
        by_folder.setdefault(str(r["target_folder"]), []).append(r)

    now_iso = datetime.now(timezone.utc).isoformat()
    enriched_count, renamed_count = 0, 0
    touched: set[str] = set()
    conn_w = open_connection(db_path)
    try:
        with conn_w:
            for old_folder, items in by_folder.items():
                thumb_paths = select_representative_thumbs(thumbs, items, min_count=3, max_count=6)
                dates = sorted(str(it["captured_at"])[:10] for it in items if it["captured_at"])
                locs = sorted({str(it["location_label"]) for it in items if it["location_label"]})
                is_manual = any(int(it["is_manual_folder"] or 0) == 1 for it in items)
                res = _query_ai_for_folder(
                    old_folder,
                    thumb_paths,
                    locs,
                    [],
                    dates[0] if dates else None,
                    dates[-1] if dates else None,
                    len(items),
                    cli_cmd=cli_cmd,
                    model=model,
                    people_dir=people_dir,
                )
                new_folder = _compute_target_folder(old_folder, res["title"], is_manual, preserve_manual)
                if new_folder != old_folder:
                    conn_w.execute(
                        "UPDATE media_items SET target_folder = ?, target_filename = '__enr_' || id "
                        "WHERE job_id = ? AND target_folder = ?",
                        (new_folder, job_id, old_folder),
                    )
                    touched.add(new_folder)
                    renamed_count += 1
                conn_w.execute(
                    "INSERT INTO folder_descriptions (folder_path, title, summary, keywords_json, updated_at) "
                    "VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(folder_path) DO UPDATE SET "
                    "title = excluded.title, summary = excluded.summary, "
                    "keywords_json = excluded.keywords_json, updated_at = excluded.updated_at",
                    (
                        new_folder,
                        res["title"],
                        res["summary"],
                        json.dumps(res["keywords"], ensure_ascii=False),
                        now_iso,
                    ),
                )
                enriched_count += 1
            for tf in sorted(touched):
                recompute_filenames(conn_w, job_id, tf)
    finally:
        conn_w.close()
    return {"job_id": job_id, "enriched_folders": enriched_count, "renamed_folders": renamed_count}
