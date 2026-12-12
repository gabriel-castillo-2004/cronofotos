"""2-role consensus debate (Curador -> Auditor) for folder batches."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from photo_organizer.adapters.ai_agy_client import (
    _ORIG_SUBPROCESS_RUN,
    DEFAULT_AGY_MODEL,
    clean_label,
    invoke_agy_json,
    resolve_agy_binary,
)
from photo_organizer.adapters.ai_people_context import (
    load_people_labels,
    load_whitelisted_face_clusters,
    resolve_face_clusters_dir,
)
from photo_organizer.db import open_connection, recompute_filenames
from photo_organizer.services.ai_tree_optimizer import _stage_chunk_payload


def _merge_debate_decisions(
    batch_summaries: list[dict[str, Any]],
    proposals: list[Any],
    raw_decisions: list[Any],
) -> list[dict[str, Any]]:
    props_by_f = {str(p.get("folder")): p for p in proposals if isinstance(p, dict) and p.get("folder")}
    decs_by_f = {str(d.get("folder")): d for d in raw_decisions if isinstance(d, dict) and d.get("folder")}
    final_decisions: list[dict[str, Any]] = []
    for f in batch_summaries[:5]:
        f_path = str(f.get("folder") or "")
        prop, dec = props_by_f.get(f_path, {}), decs_by_f.get(f_path, {})
        raw_name = str(dec.get("final_name") or prop.get("proposed_name") or "").strip()
        if raw_name.startswith("01_Recuerdos/") and " - " in raw_name:
            raw_name = raw_name.split(" - ", 1)[1].strip()
        c_name = clean_label(raw_name)
        mw = dec.get("merge_with")
        final_decisions.append(
            {
                "folder": f_path,
                "final_name": c_name,
                "merge_with": mw.strip() or None if isinstance(mw, str) else None,
                "curador": prop.get("proposed_name"),
                "auditor": c_name,
                "reason": str(dec.get("reason") or prop.get("reason") or "Consenso Curador + Auditor"),
            }
        )
    return final_decisions


def debate_folder_batch_with_agy(
    batch_summaries: list[dict[str, Any]],
    *,
    cli_command: str = "agy",
    model: str = DEFAULT_AGY_MODEL,
    timeout: float = 60.0,
    people_dir: Path | str | None = None,
    face_clusters_dir: Path | str | None = None,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Run 2-role consensus debate (Curador -> Auditor) on a batch of up to 5 folders."""
    if not batch_summaries:
        return {"ok": True, "decisions": [], "history": []}

    cmd_bin = (cli_command or "agy").strip() or "agy"
    resolved_bin, is_std = resolve_agy_binary(cmd_bin)
    selected_model = (model or DEFAULT_AGY_MODEL).strip() or DEFAULT_AGY_MODEL
    if resolved_bin is None and not (subprocess.run is _ORIG_SUBPROCESS_RUN and is_std):
        return {
            "ok": False,
            "paused": True,
            "is_quota_or_auth": True,
            "error_reason": f"binario '{cmd_bin}' no encontrado",
        }

    resolved_fc = resolve_face_clusters_dir(face_clusters_dir, data_dir, people_dir)
    has_clusters, whitelisted = load_whitelisted_face_clusters(resolved_fc)
    legacy_people = [] if has_clusters else load_people_labels(people_dir)

    tmp_dir = tempfile.mkdtemp(prefix="agy_debate_")
    try:
        compact, add_dirs, people_hint = _stage_chunk_payload(
            batch_summaries[:5], has_clusters, whitelisted, people_dir, legacy_people
        )

        def _argv(prompt_text: str) -> list[str]:
            return [
                resolved_bin or cmd_bin,
                "-m",
                selected_model,
                *[x for d in add_dirs for x in ("--add-dir", str(d))],
                "-p",
                prompt_text,
            ]

        curador_prompt = (
            "Actúa como Agente Curador de fotografías. Analiza las miniaturas de escena y rostros "
            "detectados para proponer nombres buscables en español con formato 'Evento + Personas Clave + Lugar'. "
            f"{people_hint} Responde ÚNICAMENTE con JSON válido: "
            '{"proposals": [{"folder": "...", "proposed_name": "...", "reason": "..."}]}. '
            "Carpetas: " + json.dumps(compact, ensure_ascii=False)
        )
        curador_json, err1, is_q1 = invoke_agy_json(_argv(curador_prompt), timeout=timeout)
        if curador_json is None:
            return {
                "ok": False,
                "paused": True,
                "is_quota_or_auth": is_q1,
                "error_reason": err1 or "Error en Agente Curador",
            }

        proposals = curador_json.get("proposals") if isinstance(curador_json.get("proposals"), list) else []
        auditor_prompt = (
            "Actúa como Agente Auditor. Revisa las propuestas del Agente Curador, corrige nombres "
            "genéricos difíciles de buscar en Google Drive, sugiere fusiones (merge_with) y consolida "
            "el nombre final en español. "
            "Responde ÚNICAMENTE con JSON válido: "
            '{"decisions": [{"folder": "...", "final_name": "...", "merge_with": null, "reason": "..."}]}. '
            "Propuestas del Curador: "
            + json.dumps(proposals, ensure_ascii=False)
            + " Carpetas: "
            + json.dumps(compact, ensure_ascii=False)
        )
        auditor_json, err2, is_q2 = invoke_agy_json(_argv(auditor_prompt), timeout=timeout)
        if auditor_json is None:
            return {
                "ok": False,
                "paused": True,
                "is_quota_or_auth": is_q2,
                "error_reason": err2 or "Error en Agente Auditor",
            }

        raw_decs = auditor_json.get("decisions") if isinstance(auditor_json.get("decisions"), list) else []
        return {
            "ok": True,
            "decisions": _merge_debate_decisions(batch_summaries, proposals, raw_decs),
            "engine": f"agy · {selected_model}",
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def commit_debate_batch(db_path: Path, jid: str, decisions: list[dict[str, Any]]) -> int:
    """Persist one batch of AI debate folder decisions to SQLite."""
    conn = open_connection(db_path)
    touched, count = set(), 0
    batch_ts = datetime.now(timezone.utc).isoformat()
    try:
        with conn:
            for dec in decisions:
                old_f = str(dec.get("folder") or "")
                if not old_f:
                    continue
                new_f = old_f
                mw = dec.get("merge_with")
                fn = str(dec.get("final_name") or "").strip()
                if isinstance(mw, str) and mw.strip():
                    new_f = mw.strip()
                elif fn and len(parts := old_f.split("/")) >= 3:
                    new_f = f"{parts[0]}/{parts[1]}/{parts[2].split(' - ')[0]} - {fn}"
                if new_f != old_f:
                    conn.execute(
                        "UPDATE media_items SET target_folder = ? WHERE job_id = ? AND target_folder = ?",
                        (new_f, jid, old_f),
                    )
                    conn.execute(
                        "DELETE FROM folder_debate_state WHERE job_id = ? AND folder = ?",
                        (jid, old_f),
                    )
                    touched.add(new_f)
                hist = [{"curador": dec.get("curador"), "auditor": new_f, "reason": dec.get("reason")}]
                conn.execute(
                    "INSERT INTO folder_debate_state (job_id, folder, status, history_json, updated_at) "
                    "VALUES (?, ?, 'debated', ?, ?) "
                    "ON CONFLICT(job_id, folder) DO UPDATE SET "
                    "status = 'debated', history_json = excluded.history_json, updated_at = excluded.updated_at",
                    (jid, new_f, json.dumps(hist, ensure_ascii=False), batch_ts),
                )
                count += 1
            for tf in sorted(touched):
                recompute_filenames(conn, jid, tf)
    finally:
        conn.close()
    return count
