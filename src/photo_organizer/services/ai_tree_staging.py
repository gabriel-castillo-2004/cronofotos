"""Staging helpers and deterministic fallback suggestions for AI tree optimization."""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from photo_organizer.adapters.ai_people_context import (
    collect_add_dirs,
    collect_candidate_image_paths,
    prepare_temp_thumb,
    resolve_folder_whitelisted_people,
    select_representative_thumb_paths,
)
from photo_organizer.thumbnails import extract_top_face_crops

_FORBIDDEN_TEMPLATE_TOKENS = ("__", "placeholder", "sample")
_FORBIDDEN_FIXED_LABELS = ("sesión mañana", "sesión tarde", "sesion manana", "sesion tarde")


def is_clean_suggestion_text(val: Any, *, forbid_fixed_labels: bool = False) -> bool:
    """Validate that an AI or fallback suggestion string contains no template or banned labels."""
    if not isinstance(val, str) or not val.strip():
        return False
    low = val.lower()
    if any(tok in low for tok in _FORBIDDEN_TEMPLATE_TOKENS):
        return False
    return not (forbid_fixed_labels and any(lbl in low for lbl in _FORBIDDEN_FIXED_LABELS))


def _can_merge_consecutive(f1: dict[str, Any], f2: dict[str, Any]) -> dict[str, Any] | None:
    if (
        int(f1.get("count", 0)) >= 4
        or int(f2.get("count", 0)) >= 4
        or f1.get("location_label") != f2.get("location_label")
    ):
        return None
    d1 = str(f1.get("end_date") or "")[:10]
    d2 = str(f2.get("start_date") or "")[:10]
    if not d1 or not d2:
        return None
    try:
        gap_days = (datetime.fromisoformat(d2) - datetime.fromisoformat(d1)).days
    except ValueError:
        return None
    if 0 <= gap_days <= 1 and len(p1 := str(f1["folder"]).split("/")) >= 3:
        start_prefix = str(f1.get("start_date") or d1)[:10]
        return {
            "type": "merge",
            "before": [str(f1["folder"]), str(f2["folder"])],
            "after": f"01_Recuerdos/{p1[1]}/{start_prefix} al {d2[5:10]} - Eventos Cercanos",
            "reason": "Carpetas consecutivas pequeñas en la misma zona",
        }
    return None


def deterministic_tree_suggestions(folder_summaries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Generate deterministic split/rename/merge suggestions when agy CLI is unavailable."""
    suggestions: list[dict[str, Any]] = []
    ordered = sorted(folder_summaries, key=lambda f: str(f.get("folder", "")))
    for f in ordered:
        folder = str(f.get("folder", ""))
        cnt = int(f.get("count", 0))
        gap = float(f.get("max_gap_hours", 0.0))
        loc = str(f.get("location_label") or "").strip()
        if cnt > 25 and gap >= 3.0 and not f.get("is_midnight_merged"):
            base = folder.split(" - ")[0] if " - " in folder else folder
            suggestions.append(
                {
                    "type": "split",
                    "before": folder,
                    "after": [f"{base} - Primera Parte", f"{base} - Segunda Parte"],
                    "reason": "Carpeta con más de 25 archivos y salto temporal interno >= 3 horas",
                }
            )
        elif folder.endswith(" - Eventos del día") and loc and not loc.startswith("GPS "):
            city = loc.split(",")[0].strip()
            if city and is_clean_suggestion_text(city):
                suggestions.append(
                    {
                        "type": "rename",
                        "before": folder,
                        "after": f"{folder.rsplit(' - ', 1)[0]} - {city}",
                        "reason": f"Ubicación GPS detectada en {city}",
                    }
                )
    for i in range(len(ordered) - 1):
        if merged := _can_merge_consecutive(ordered[i], ordered[i + 1]):
            suggestions.append(merged)
    return suggestions


def _resolve_fallback_thumb_dirs(chunk: list[dict[str, Any]]) -> list[Path | str]:
    tdirs = [
        str(Path(str(f["thumb_path"])).parent)
        for f in chunk
        if f.get("thumb_path") and Path(str(f["thumb_path"])).exists()
    ]
    if not tdirs:
        return []
    try:
        common = Path(os.path.commonpath(tdirs))
        return [common if common.exists() else Path(tdirs[0])]
    except ValueError:
        return [Path(tdirs[0])]


def stage_chunk_payload(
    chunk: list[dict[str, Any]],
    has_clusters: bool,
    whitelisted_clusters: list[dict[str, Any]],
    people_dir: Path | str | None,
    legacy_people_labels: list[str],
) -> tuple[list[dict[str, Any]], list[Path], str]:
    """Stage up to 3 scene thumbnails and 4 face crops per folder for agy --add-dir."""
    tmp_dir = tempfile.mkdtemp(prefix="agy_thumbs_")
    atexit.register(shutil.rmtree, tmp_dir, True)
    tmp_root = Path(tmp_dir)
    compact: list[dict[str, Any]] = []
    has_prepared = False
    batch_people: list[str] = []

    for f_idx, f in enumerate(chunk):
        prepared = []
        for t_idx, src_p in enumerate(select_representative_thumb_paths(f, limit=3)):
            dst_p = tmp_root / f"folder_{f_idx:02d}_scene_{t_idx + 1}.jpg"
            prepare_temp_thumb(src_p, dst_p, max_dim=320)
            prepared.append(str(dst_p))
            has_prepared = True
        face_crops = extract_top_face_crops(
            collect_candidate_image_paths(f), tmp_root, max_faces=4, file_prefix=f"folder_{f_idx:02d}_face"
        )
        if face_crops:
            has_prepared = True
        confirmed = resolve_folder_whitelisted_people(f.get("media_ids"), whitelisted_clusters) if has_clusters else []
        for pname in confirmed:
            if pname not in batch_people:
                batch_people.append(pname)
        entry: dict[str, Any] = {
            "folder": f.get("folder"),
            "count": f.get("count"),
            "start_date": f.get("start_date"),
            "end_date": f.get("end_date"),
            "location": f.get("location_label"),
            "max_gap_hours": f.get("max_gap_hours"),
            "is_midnight_merged": bool(f.get("is_midnight_merged", False)),
            "thumbnails": prepared or ([f.get("thumb_path")] if f.get("thumb_path") else []),
            "face_crops": [str(p) for p in face_crops],
        }
        if confirmed:
            entry["personas_confirmadas"] = confirmed
        compact.append(entry)

    extra_dirs: list[Path | str] = [tmp_root] if has_prepared else _resolve_fallback_thumb_dirs(chunk)
    add_dirs = collect_add_dirs(None if has_clusters else people_dir, extra_dirs)
    if has_clusters and batch_people:
        hint = f" Personas confirmadas presentes en estas carpetas: {', '.join(batch_people)}."
    elif not has_clusters and legacy_people_labels:
        hint = f" Personas clave de referencia en personas_referencia/: {', '.join(legacy_people_labels)}."
    else:
        hint = ""
    return compact, add_dirs, hint
