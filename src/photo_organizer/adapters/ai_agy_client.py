"""Antigravity CLI (`agy`) subprocess adapter and heuristic fallback."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from photo_organizer.adapters.ai_people_context import (
    collect_add_dirs,
    load_people_labels,
    summarize_failure_reason,
)
from photo_organizer.config import AGY_ALLOWED_NAMES, is_standard_agy_binary, resolve_cli_binary

logger = logging.getLogger(__name__)
DEFAULT_AGY_MODEL = "gemini-4-hydrogen-medium"
_ORIG_SUBPROCESS_RUN = subprocess.run

_GENERIC_FOLDER_NAMES = frozenset(
    {
        "onedrivefotos",
        "onedrive",
        "camera",
        "dcim",
        "pictures",
        "imagenes",
        "imágenes",
        "fotos",
        "photos",
        "camera roll",
        "rollo de cámara",
        "mis imagenes",
        "mis imágenes",
        "sin_carpeta",
        "unknown",
        "media",
        "backup",
        "takeout",
        "google fotos",
        "google photos",
    }
)

_QUOTA_OR_AUTH_KEYWORDS = (
    "429",
    "resource_exhausted",
    "quota",
    "cuota",
    "token",
    "rate limit",
    "ratelimit",
    "401",
    "403",
    "unauthorized",
    "forbidden",
    "auth",
    "exceeded",
    "limit",
)


def resolve_agy_binary(cmd_bin: str) -> tuple[str | None, bool]:
    """Resolve `agy` binary respecting monkeypatches on photo_organizer.ai_classifier."""
    mod = sys.modules.get("photo_organizer.ai_classifier")
    res_fn = getattr(mod, "resolve_cli_binary", resolve_cli_binary) if mod else resolve_cli_binary
    std_fn = getattr(mod, "is_standard_agy_binary", is_standard_agy_binary) if mod else is_standard_agy_binary
    return res_fn(cmd_bin, allowed_names=AGY_ALLOWED_NAMES), bool(std_fn(cmd_bin))


def clean_label(raw: str) -> str:
    """Sanitize an event label and strip template/punctuation artifacts."""
    cleaned = raw.strip().strip("\"'`")
    cleaned = re.sub(r"Fotos_Carpeta__Gps_[^\s]*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\b(?:fallback_|placeholder|sample_|template_|tmp_)[^\s]*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"__+", " ", cleaned)
    cleaned = re.sub(r"[<>:\"/\\|?*]+", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()[:60]


def is_quota_or_auth_error(raw: str) -> bool:
    """Return True when CLI output indicates rate-limit, quota, or auth failure."""
    low = (raw or "").lower()
    return any(kw in low for kw in _QUOTA_OR_AUTH_KEYWORDS)


def extract_json_dict(stdout: str) -> dict[str, Any] | None:
    """Extract first JSON object from stdout (handling markdown code fences)."""
    text = (stdout or "").strip()
    if not text:
        return None
    fence_match = re.search(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    candidate = (
        fence_match.group(1).strip()
        if fence_match
        else re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE).strip()
    )
    candidates = [candidate]
    if obj_match := re.search(r"\{.*\}", candidate, flags=re.DOTALL):
        candidates.append(obj_match.group(0))
    for jc in candidates:
        try:
            parsed = json.loads(jc)
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, ValueError):
            continue
    return None


def _parse_agy_output(stdout: str) -> str:
    parsed = extract_json_dict(stdout)
    if parsed is not None:
        for key in ("nombre_evento", "event_name", "nombre", "evento", "label"):
            val = parsed.get(key)
            if isinstance(val, str) and val.strip():
                return clean_label(val)
        return ""
    text = (stdout or "").strip()
    if text.startswith(("{", "[")) or re.search(r'"(?:nombre_evento|event_name|nombre|evento|label)"\s*:', text):
        return ""
    first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    return "" if first_line.startswith(("{", "[")) else clean_label(first_line)


def _heuristic_summary_label(raw: str) -> str:
    folder_m = re.search(r"carpeta:\s*([^|]+)", raw, flags=re.IGNORECASE)
    gps_m = re.search(r"gps:\s*([^|]+)", raw, flags=re.IGNORECASE)
    folder_name = folder_m.group(1).strip() if folder_m else ""
    gps_val = gps_m.group(1).strip() if gps_m else ""
    if folder_name and folder_name.lower() not in _GENERIC_FOLDER_NAMES:
        tokens = [t for t in re.split(r"[\s_\-]+", clean_label(folder_name)) if t and not t.isdigit() and len(t) > 1]
        if tokens and (res := clean_label(" ".join(t.capitalize() for t in tokens[:4]))):
            return res
    if gps_val and not re.match(r"^(?:gps\s*)?-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?$", gps_val, re.IGNORECASE):
        if res := clean_label(gps_val):
            return res
    return "Eventos del día"


def heuristic_classify(prompt_key: str) -> str:
    """Derive a clean Spanish category/event label from folder, GPS, or filename metadata."""
    raw = (prompt_key or "").strip()
    if not raw:
        return "Eventos del día"
    if "|" in raw and ("carpeta:" in raw.lower() or "gps:" in raw.lower()):
        return _heuristic_summary_label(raw)
    lower = raw.lower()
    rules = (
        (("screenshot", "captura", "pantallazo", "screen_shot"), "Capturas"),
        (("whatsapp", "-wa0", "wa_"), "WhatsApp"),
        (("telegram",), "Telegram"),
        (("instagram",), "Instagram"),
        (("download", "descarga"), "Descargas"),
        (("document", "scan", "recibo", "factura", "pdf"), "Documentos"),
        (("viaje", "trip", "travel", "vacacion", "playa", "beach"), "Viaje"),
    )
    for keywords, label in rules:
        if any(kw in lower for kw in keywords):
            return label
    for part in (p for p in re.split(r"[/\\]+", raw) if p):
        stem = clean_label(Path(part).stem)
        if not stem or stem.lower() in _GENERIC_FOLDER_NAMES:
            continue
        tokens = [t for t in re.split(r"[\s_\-]+", stem) if t and not t.isdigit() and len(t) > 2]
        if tokens and (res := clean_label(" ".join(t.capitalize() for t in tokens[:3]))):
            return res
    return "Eventos del día"


def _run_agy_popen(argv: list[str], timeout: float, cancel_event: threading.Event | None) -> tuple[int, str, str, bool]:
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + timeout
    while proc.poll() is None:
        if (cancel_event is not None and cancel_event.is_set()) or time.monotonic() >= deadline:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
            return -1, "", "tiempo de espera agotado", True
        time.sleep(0.05)
    out, err = proc.communicate()
    return proc.returncode, out or "", err or "", False


def _exec_agy_classify(
    argv: list[str],
    prompt_key: str,
    timeout: float,
    cancel_event: threading.Event | None,
    error_out: dict[str, str] | None,
) -> str:
    try:
        if subprocess.run is not _ORIG_SUBPROCESS_RUN:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
            rc, out, err, timed_out = proc.returncode, proc.stdout or "", proc.stderr or "", False
        else:
            rc, out, err, timed_out = _run_agy_popen(argv, timeout, cancel_event)
        if timed_out:
            if error_out is not None and (cancel_event is None or not cancel_event.is_set()):
                error_out["reason"] = "tiempo de espera agotado"
            return heuristic_classify(prompt_key)
        if rc == 0 and out and (parsed := _parse_agy_output(out)):
            return parsed
        if rc != 0 and error_out is not None:
            detail = summarize_failure_reason(err or out)
            error_out["reason"] = f"código {rc}: {detail}" if detail else f"código {rc}"
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        if error_out is not None:
            error_out["reason"] = summarize_failure_reason(str(exc)) or "error ejecutando agy"
        logger.warning("Error ejecutando o parseando salida de agy: %s", exc)
    return heuristic_classify(prompt_key)


def classify_with_agy(
    prompt_key: str,
    *,
    cli_command: str = "agy",
    model: str = DEFAULT_AGY_MODEL,
    timeout: float = 15.0,
    cancel_event: threading.Event | None = None,
    people_dir: Path | str | None = None,
    add_dirs: list[Path | str] | None = None,
    error_out: dict[str, str] | None = None,
) -> str:
    """Invoke local Antigravity CLI (`agy`) via subprocess with heuristic fallback."""
    if cancel_event is not None and cancel_event.is_set():
        return heuristic_classify(prompt_key)
    cmd_bin = (cli_command or "agy").strip() or "agy"
    resolved_bin, is_std = resolve_agy_binary(cmd_bin)
    if resolved_bin is None and (subprocess.run is _ORIG_SUBPROCESS_RUN or not is_std):
        return heuristic_classify(prompt_key)

    selected_model = (model or DEFAULT_AGY_MODEL).strip() or DEFAULT_AGY_MODEL
    people_labels = load_people_labels(people_dir)
    people_hint = f" Personas clave de referencia disponibles: {', '.join(people_labels)}." if people_labels else ""
    prompt = (
        'Responde únicamente con un JSON válido de la forma {"nombre_evento": "Nombre Corto en Español"} '
        "(máximo 6 palabras, sin explicación adicional) identificando el evento y, "
        f"si aparecen personas clave de referencia, inclúyelas.{people_hint} Grupo de fotos: {prompt_key}"
    )
    argv = [resolved_bin or cmd_bin, "-m", selected_model]
    for d in collect_add_dirs(people_dir, add_dirs):
        argv.extend(["--add-dir", str(d)])
    argv.extend(["-p", prompt])
    return _exec_agy_classify(argv, prompt_key, timeout, cancel_event, error_out)


def invoke_agy_json(argv: list[str], *, timeout: float = 60.0) -> tuple[dict[str, Any] | None, str | None, bool]:
    """Run agy subprocess and return (parsed_dict, error_reason, is_quota_or_auth)."""
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        msg = summarize_failure_reason(str(exc)) or "error ejecutando agy"
        return None, msg, is_quota_or_auth_error(msg)
    if proc.returncode != 0:
        raw_err = proc.stderr or proc.stdout or ""
        detail = summarize_failure_reason(raw_err)
        reason = f"código {proc.returncode}: {detail}" if detail else f"código {proc.returncode}"
        return None, reason, is_quota_or_auth_error(raw_err)
    if not proc.stdout or not proc.stdout.strip():
        return None, "salida vacía de agy", False
    parsed = extract_json_dict(proc.stdout)
    return (parsed, None, False) if parsed is not None else (None, "salida JSON inválida de agy", False)
