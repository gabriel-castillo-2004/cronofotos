"""Pure 4-root taxonomy heuristics and deterministic filename assignment."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

from photo_organizer.config import VIDEO_EXTENSIONS
from photo_organizer.domain.models import ClusterItem, parse_iso_dt

SCREENSHOT_RE = re.compile(
    r"(screenshot|captura|pantallazo|screen[-_\s]?shot|screen[-_\s]?recording|grabaci[oó]n|img[-_]?e\d+)",
    re.IGNORECASE,
)
WHATSAPP_RE = re.compile(
    r"(whatsapp|img-\d{8}-wa\d+|vid-\d{8}-wa\d+|[-_]wa\d{3,}|fb_img|telegram|instagram|messenger)",
    re.IGNORECASE,
)
DOCUMENT_RE = re.compile(r"(scan|receipt|factura|ticket|documento|doc[-_]\d+)", re.IGNORECASE)

_TINY_IMAGE_BYTES = 15 * 1024
_LIVE_PHOTO_MAX_VIDEO_SEC = 3.0

GENERIC_EXPORT_FOLDER_NAMES: frozenset[str] = frozenset(
    {
        "google fotos",
        "google photos",
        "takeout",
        "camera",
        "dcim",
        "camera roll",
        "imagenes",
        "imágenes",
        "pictures",
        "photos",
        "fotos",
    }
)


def is_generic_export_name(name: str | None) -> bool:
    """Return True if name is a generic export/camera folder such as 'Google Fotos' or 'Takeout'."""
    cleaned = " ".join((name or "").strip().lower().split())
    return cleaned in GENERIC_EXPORT_FOLDER_NAMES


def clean_generic_folder_name(target_folder: str, location_label: str | None = None) -> str:
    """Strip generic Takeout/camera suffixes from '01_Recuerdos/YYYY/YYYY-MM - <Suffix>'."""
    parts = str(target_folder or "").split("/")
    if len(parts) < 3 or parts[0] != "01_Recuerdos":
        return target_folder
    leaf = parts[2]
    if " - " not in leaf:
        return target_folder
    prefix, suffix = leaf.split(" - ", 1)
    if not is_generic_export_name(suffix):
        return target_folder
    loc = (location_label or "").strip()
    if loc and not loc.startswith("GPS ") and not is_generic_export_name(loc):
        return f"{parts[0]}/{parts[1]}/{prefix} - {loc}"
    return f"{parts[0]}/{parts[1]}/{prefix}"


def is_screenshot_or_document(filename: str) -> str | None:
    """Detect screenshots, WhatsApp/social forwards, or documents by filename."""
    if SCREENSHOT_RE.search(filename):
        return "Capturas"
    if WHATSAPP_RE.search(filename):
        return "WhatsApp"
    if DOCUMENT_RE.search(filename):
        return "Documentos"
    return None


def is_tiny_or_sticker(item: ClusterItem) -> bool:
    """Return True for webp stickers without camera EXIF or tiny (<15KB) images."""
    ext_low = item.ext.lower()
    if ext_low in VIDEO_EXTENSIONS:
        return False
    if ext_low == ".webp" and not item.has_camera_exif:
        return True
    return item.file_size is not None and 256 <= item.file_size < _TINY_IMAGE_BYTES


def classify_non_memory_item(
    item: ClusterItem,
    dt: datetime | None,
    *,
    separate_captures: bool,
) -> dict[str, Any] | None:
    """Route duplicates, manual-review, captures/documents, or social/downloads."""
    if item.is_duplicate:
        return {
            "target_folder": "_Duplicados",
            "location_label": None,
            "route_reason": "duplicate_sha256",
        }
    if item.route_reason == "_Revision_Manual":
        return {
            "target_folder": "_Revision_Manual",
            "location_label": None,
            "route_reason": "ambiguous_sidecar",
        }
    if separate_captures:
        fname = Path(item.source_path).name
        year_or_nodate = dt.strftime("%Y") if dt else "Sin_Fecha"
        special = is_screenshot_or_document(fname)
        if special in ("Capturas", "Documentos") or (item.ext.lower() == ".png" and not item.has_camera_exif):
            return {
                "target_folder": f"02_Capturas_y_Documentos/{year_or_nodate}",
                "location_label": None,
                "route_reason": "classified_capturas",
            }
        if special == "WhatsApp" or is_tiny_or_sticker(item):
            return {
                "target_folder": f"03_Redes_y_Descargas/{year_or_nodate}",
                "location_label": None,
                "route_reason": "classified_redes",
            }
    if dt is None:
        return {
            "target_folder": "_Revision_Manual",
            "location_label": None,
            "route_reason": "undated",
        }
    return None


def _is_short_live_video(item: ClusterItem) -> bool:
    return (
        item.ext.lower() in VIDEO_EXTENSIONS
        and item.duration_sec is not None
        and item.duration_sec <= _LIVE_PHOTO_MAX_VIDEO_SEC
    )


def assign_deterministic_filenames(
    items: list[ClusterItem],
    staged: dict[str, dict[str, Any]],
) -> None:
    """Assign deterministic YYYY-MM-DD_HH-MM-SS_###.ext with Live/Motion pairing."""
    by_folder_stamp: dict[tuple[str, str], list[ClusterItem]] = {}
    ordered = sorted(items, key=lambda it: (it.captured_at or "", it.sha256 or "", it.source_path))
    for item in ordered:
        folder = staged[item.id]["target_folder"]
        dt = parse_iso_dt(item.captured_at)
        stamp = dt.strftime("%Y-%m-%d_%H-%M-%S") if dt else "0000-00-00_00-00-00"
        by_folder_stamp.setdefault((folder, stamp), []).append(item)

    for (_folder, stamp), group in by_folder_stamp.items():
        images = [it for it in group if it.ext.lower() not in VIDEO_EXTENSIONS]
        short_vids = [it for it in group if _is_short_live_video(it)]
        other_vids = [it for it in group if it.ext.lower() in VIDEO_EXTENSIONS and it not in short_vids]
        counter = 0
        paired: set[str] = set()
        for img in images:
            counter += 1
            staged[img.id]["target_filename"] = f"{stamp}_{counter:03d}{img.ext}"
            if short_vids:
                vid = short_vids.pop(0)
                paired.add(vid.id)
                staged[vid.id]["target_filename"] = f"{stamp}_{counter:03d}{vid.ext}"
        for vid in short_vids + other_vids:
            if vid.id not in paired:
                counter += 1
                staged[vid.id]["target_filename"] = f"{stamp}_{counter:03d}{vid.ext}"
