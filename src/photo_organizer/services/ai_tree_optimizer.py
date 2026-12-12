"""Visual + structural AI tree optimization service with deterministic fallback."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import threading
from pathlib import Path
from typing import Any

from photo_organizer.adapters.ai_agy_client import (
    _ORIG_SUBPROCESS_RUN,
    DEFAULT_AGY_MODEL,
    resolve_agy_binary,
)
from photo_organizer.adapters.ai_people_context import (
    load_people_labels,
    load_whitelisted_face_clusters,
    resolve_face_clusters_dir,
    summarize_failure_reason,
)
from photo_organizer.services.ai_tree_staging import (
    deterministic_tree_suggestions as _deterministic_tree_suggestions,
)
from photo_organizer.services.ai_tree_staging import (
    is_clean_suggestion_text as _is_clean_suggestion_text,
)
from photo_organizer.services.ai_tree_staging import (
    stage_chunk_payload as _stage_chunk_payload,
)

logger = logging.getLogger(__name__)


def _sanitize_rename(before: Any, after: Any, reason: str, forbid_fixed_labels: bool) -> dict[str, Any] | None:
    ok = (
        _is_clean_suggestion_text(before, forbid_fixed_labels=forbid_fixed_labels)
        and _is_clean_suggestion_text(after, forbid_fixed_labels=forbid_fixed_labels)
        and before != after
    )
    if not ok:
        return None
    return {"type": "rename", "before": str(before).strip(), "after": str(after).strip(), "reason": reason}


def _sanitize_merge(before: Any, after: Any, reason: str, forbid_fixed_labels: bool) -> dict[str, Any] | None:
    if not isinstance(before, list) or len(before) < 2:
        return None
    if not all(_is_clean_suggestion_text(b, forbid_fixed_labels=forbid_fixed_labels) for b in before):
        return None
    if not _is_clean_suggestion_text(after, forbid_fixed_labels=forbid_fixed_labels):
        return None
    return {"type": "merge", "before": [str(b).strip() for b in before], "after": str(after).strip(), "reason": reason}


def _sanitize_split(
    before: Any,
    after: Any,
    reason: str,
    folder_meta: dict[str, dict[str, Any]],
    forbid_fixed_labels: bool,
) -> dict[str, Any] | None:
    if (
        not _is_clean_suggestion_text(before, forbid_fixed_labels=forbid_fixed_labels)
        or not isinstance(after, list)
        or len(after) < 2
    ):
        return None
    if not all(_is_clean_suggestion_text(a, forbid_fixed_labels=forbid_fixed_labels) for a in after):
        return None
    meta = folder_meta.get(str(before).strip())
    if meta is not None and (
        meta.get("is_midnight_merged")
        or int(meta.get("count", 0)) <= 25
        or float(meta.get("max_gap_hours", 0.0)) < 3.0
    ):
        return None
    return {"type": "split", "before": str(before).strip(), "after": [str(a).strip() for a in after], "reason": reason}


def _sanitize_suggestion(
    raw: dict[str, Any],
    folder_meta: dict[str, dict[str, Any]],
    *,
    forbid_fixed_labels: bool = False,
) -> dict[str, Any] | None:
    stype = str(raw.get("type", "")).strip().lower()
    if stype not in {"rename", "merge", "split"}:
        return None
    reason = str(raw.get("reason", "")).strip() or "Optimización estructural sugerida"
    if not _is_clean_suggestion_text(reason, forbid_fixed_labels=forbid_fixed_labels):
        return None
    before, after = raw.get("before"), raw.get("after")
    if stype == "rename":
        return _sanitize_rename(before, after, reason, forbid_fixed_labels)
    if stype == "merge":
        return _sanitize_merge(before, after, reason, forbid_fixed_labels)
    return _sanitize_split(before, after, reason, folder_meta, forbid_fixed_labels)


def _parse_suggestions_json(
    stdout: str,
    folder_meta: dict[str, dict[str, Any]],
    *,
    forbid_fixed_labels: bool = False,
) -> list[dict[str, Any]] | None:
    text = (stdout or "").strip()
    if not text:
        return None
    fence_match = re.search(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    candidate = fence_match.group(1).strip() if fence_match else text
    candidates = [candidate]
    if obj_match := re.search(r"\{.*\}", candidate, flags=re.DOTALL):
        candidates.append(obj_match.group(0))
    for jc in candidates:
        try:
            parsed = json.loads(jc)
            if isinstance(parsed, dict) and isinstance(parsed.get("suggestions"), list):
                return [
                    s
                    for item in parsed["suggestions"]
                    if isinstance(item, dict)
                    and (s := _sanitize_suggestion(item, folder_meta, forbid_fixed_labels=forbid_fixed_labels))
                    is not None
                ]
        except (json.JSONDecodeError, ValueError):
            continue
    return None


def _run_agy_tree_batch(
    chunk: list[dict[str, Any]],
    *,
    resolved_bin: str,
    selected_model: str,
    timeout: float,
    folder_meta: dict[str, dict[str, Any]],
    forbid_fixed_labels: bool,
    has_clusters: bool,
    whitelisted: list[dict[str, Any]],
    people_dir: Path | str | None,
    legacy_people: list[str],
) -> tuple[list[dict[str, Any]] | None, str | None]:
    compact, add_dirs, people_hint = _stage_chunk_payload(
        chunk, has_clusters, whitelisted, people_dir, legacy_people
    )
    prompt = (
        "Lee directamente desde disco los archivos de imagen adjuntos en los directorios (--add-dir): "
        "hasta 3 miniaturas de escena por carpeta, hasta 4 recortes de rostros y personas clave si existen. "
        "Identifica la actividad, evento, recinto o artista visible y las personas clave presentes."
        f"{people_hint} Analiza estas carpetas (máximo 12 por lote) y responde ÚNICAMENTE con JSON válido "
        '{"suggestions": [{"type": "rename|merge|split", "before": ..., "after": ..., "reason": "..."}]}. '
        "Reglas: usa títulos descriptivos reales en español; NUNCA uses etiquetas fijas como 'Sesión Mañana' o "
        "'Sesión Tarde'; split solo si count > 25, max_gap_hours >= 3.0 y is_midnight_merged es false. Carpetas: "
        + json.dumps(compact, ensure_ascii=False)
    )
    argv = [resolved_bin, "-m", selected_model, *[x for d in add_dirs for x in ("--add-dir", str(d))], "-p", prompt]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
        if proc.returncode != 0:
            detail = summarize_failure_reason(proc.stderr or proc.stdout)
            return None, f"código {proc.returncode}: {detail}" if detail else f"código {proc.returncode}"
        if not proc.stdout or not proc.stdout.strip():
            return None, "salida vacía de agy"
        parsed = _parse_suggestions_json(proc.stdout, folder_meta, forbid_fixed_labels=forbid_fixed_labels)
        if parsed is None:
            snippet = summarize_failure_reason(proc.stdout, max_len=80)
            return None, f"salida JSON inválida de agy ({snippet})" if snippet else "salida JSON inválida de agy"
        return parsed, None
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        detail = summarize_failure_reason(str(exc))
        return None, f"error ejecutando agy: {detail}" if detail else "error ejecutando agy"


def suggest_tree_optimizations(
    folder_summaries: list[dict[str, Any]],
    *,
    cli_command: str = "agy",
    model: str = DEFAULT_AGY_MODEL,
    timeout: float = 60.0,
    cancel_event: threading.Event | None = None,
    forbid_fixed_labels: bool = False,
    people_dir: Path | str | None = None,
    face_clusters_dir: Path | str | None = None,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Analyze folder metadata + 3 scene thumbs + up to 4 face crops + key people via agy."""
    if not folder_summaries:
        return {"engine": "Fallback determinista local", "suggestions": []}
    folder_meta = {str(f["folder"]): f for f in folder_summaries if f.get("folder")}
    cmd_bin = (cli_command or "agy").strip() or "agy"
    resolved_bin, is_std = resolve_agy_binary(cmd_bin)
    selected_model = (model or DEFAULT_AGY_MODEL).strip() or DEFAULT_AGY_MODEL
    if cancel_event is not None and cancel_event.is_set():
        return {
            "engine": "Fallback determinista local (operación cancelada)",
            "error_reason": "operación cancelada",
            "suggestions": _deterministic_tree_suggestions(folder_summaries),
        }
    if resolved_bin is None and not (subprocess.run is not _ORIG_SUBPROCESS_RUN and is_std):
        reason = f"binario '{cmd_bin}' no encontrado"
        return {
            "engine": f"Fallback determinista local ({reason})",
            "error_reason": reason,
            "suggestions": _deterministic_tree_suggestions(folder_summaries),
        }

    resolved_fc = resolve_face_clusters_dir(face_clusters_dir, data_dir, people_dir)
    has_clusters, whitelisted = load_whitelisted_face_clusters(resolved_fc)
    legacy_people = [] if has_clusters else load_people_labels(people_dir)
    all_suggestions: list[dict[str, Any]] = []
    failure_reason: str | None = None

    for i in range(0, len(folder_summaries), 12):
        if cancel_event is not None and cancel_event.is_set():
            failure_reason = "operación cancelada"
            break
        parsed, err = _run_agy_tree_batch(
            folder_summaries[i : i + 12],
            resolved_bin=resolved_bin or cmd_bin,
            selected_model=selected_model,
            timeout=timeout,
            folder_meta=folder_meta,
            forbid_fixed_labels=forbid_fixed_labels,
            has_clusters=has_clusters,
            whitelisted=whitelisted,
            people_dir=people_dir,
            legacy_people=legacy_people,
        )
        if err is not None:
            failure_reason = err
            break
        all_suggestions.extend(parsed or [])

    if failure_reason is not None:
        return {
            "engine": f"Fallback determinista local ({failure_reason})",
            "error_reason": failure_reason,
            "suggestions": _deterministic_tree_suggestions(folder_summaries),
        }
    return {"engine": f"agy · {selected_model}", "suggestions": all_suggestions}


def generate_tree_ai_suggestions(
    folder_summaries: list[dict[str, Any]],
    *,
    cli_command: str = "agy",
    model: str = DEFAULT_AGY_MODEL,
    timeout: float = 60.0,
    cancel_event: threading.Event | None = None,
    people_dir: Path | str | None = None,
    face_clusters_dir: Path | str | None = None,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Visual + structural tree optimization via agy (--add-dir) forbidding fixed session labels."""
    return suggest_tree_optimizations(
        folder_summaries,
        cli_command=cli_command,
        model=model,
        timeout=timeout,
        cancel_event=cancel_event,
        forbid_fixed_labels=True,
        people_dir=people_dir,
        face_clusters_dir=face_clusters_dir,
        data_dir=data_dir,
    )
