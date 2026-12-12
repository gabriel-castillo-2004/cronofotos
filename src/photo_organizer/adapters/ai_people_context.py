"""People reference, face-cluster whitelist, and thumbnail staging helpers for AI."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from photo_organizer.config import PEOPLE_IMAGE_EXTENSIONS


def summarize_failure_reason(raw: str, max_len: int = 140) -> str:
    """Return a concise single-line technical failure reason."""
    lines = [ln.strip() for ln in (raw or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    return re.sub(r"\s+", " ", lines[0])[:max_len]


def select_representative_thumb_paths(folder_info: dict[str, Any], limit: int = 3) -> list[Path]:
    """Pick up to `limit` representative thumbnail paths (start, mid, 75%) for a folder."""
    raw_list = folder_info.get("thumb_paths")
    candidates: list[Path] = []
    if isinstance(raw_list, (list, tuple)):
        candidates = [Path(str(it)) for it in raw_list if it and Path(str(it)).is_file()]
    if not candidates and folder_info.get("thumb_path"):
        p = Path(str(folder_info["thumb_path"]))
        if p.is_file():
            candidates.append(p)
    if not candidates:
        return []
    if len(candidates) <= limit:
        return list(dict.fromkeys(candidates))
    indices = [0, len(candidates) // 2, min(len(candidates) - 1, (len(candidates) * 3) // 4)]
    return [candidates[i] for i in dict.fromkeys(indices)][:limit]


def prepare_temp_thumb(src: Path, dst: Path, max_dim: int = 320) -> Path:
    """Save a <=320px JPEG copy into `dst` (falling back to raw copy)."""
    try:
        from PIL import Image, ImageOps

        with Image.open(src) as img:
            img = ImageOps.exif_transpose(img)
            if img.mode != "RGB":
                img = img.convert("RGB")
            img.thumbnail((max_dim, max_dim))
            img.save(dst, format="JPEG", quality=82, optimize=True)
            return dst
    except Exception:
        shutil.copy2(src, dst)
        return dst


def load_people_labels(people_dir: Path | str | None) -> list[str]:
    """Read key-people labels from people.json or image filenames in `people_dir`."""
    if not people_dir:
        return []
    pdir = Path(people_dir)
    if not pdir.is_dir():
        return []
    index_file = pdir / "people.json"
    if index_file.is_file():
        try:
            data = json.loads(index_file.read_text(encoding="utf-8"))
            if isinstance(data, list):
                labels = [
                    str(it.get("label", "")).strip()
                    for it in data
                    if isinstance(it, dict) and str(it.get("label", "")).strip()
                ]
                if labels:
                    return labels
        except (OSError, json.JSONDecodeError):
            pass
    return [
        stem
        for f in sorted(pdir.iterdir())
        if f.is_file()
        and f.suffix.lower() in PEOPLE_IMAGE_EXTENSIONS
        and (stem := f.stem.split("__", 1)[0].replace("_", " ").strip())
    ]


def resolve_face_clusters_dir(
    face_clusters_dir: Path | str | None,
    data_dir: Path | str | None,
    people_dir: Path | str | None,
) -> Path | None:
    """Resolve `<data_dir>/face_clusters` from explicit path, data_dir, or people_dir."""
    if face_clusters_dir:
        return Path(face_clusters_dir)
    if data_dir:
        return Path(data_dir) / "face_clusters"
    if people_dir:
        return Path(people_dir).parent / "face_clusters"
    return None


def is_anchor_person_label(label: str) -> bool:
    """Return True if label represents the anchor user ('Yo (ancla)')."""
    low = re.sub(r"\s+", " ", (label or "").strip().lower())
    return low in {"yo (ancla)", "yo(ancla)", "yo"} or "yo (ancla)" in low


def load_whitelisted_face_clusters(face_clusters_dir: Path | None) -> tuple[bool, list[dict[str, Any]]]:
    """Return (has_any_clusters, whitelisted_clusters) filtering unnamed/ignored entries."""
    if not face_clusters_dir or not face_clusters_dir.is_dir():
        return False, []
    records: list[dict[str, Any]] = []
    for jf in sorted(face_clusters_dir.glob("*.json")):
        try:
            data = json.loads(jf.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict) and data.get("cluster_id"):
            records.append(data)
        elif isinstance(data, list):
            records.extend(it for it in data if isinstance(it, dict) and it.get("cluster_id"))
    if not records:
        return False, []
    whitelisted = [
        rec for rec in records if not bool(rec.get("ignored", False)) and str(rec.get("label") or "").strip() != ""
    ]
    return True, whitelisted


def resolve_folder_whitelisted_people(
    media_ids: list[str] | set[str] | None,
    whitelisted_clusters: list[dict[str, Any]],
) -> list[str]:
    """Cross-reference folder media_ids against whitelisted clusters, excluding 'Yo (ancla)'."""
    folder_mids = {str(mid) for mid in (media_ids or []) if mid}
    if not folder_mids or not whitelisted_clusters:
        return []
    confirmed: list[str] = []
    for cl in whitelisted_clusters:
        label = str(cl.get("label") or "").strip()
        if not label or is_anchor_person_label(label):
            continue
        cl_mids = {str(mid) for mid in (cl.get("media_ids") or []) if mid}
        if folder_mids & cl_mids and label not in confirmed:
            confirmed.append(label)
    return confirmed


def collect_add_dirs(people_dir: Path | str | None, extra_dirs: list[Path | str] | None = None) -> list[Path]:
    """Return deduplicated existing directories to pass via `--add-dir`."""
    candidates: list[Path | str] = list(extra_dirs or [])
    if people_dir and Path(people_dir).is_dir():
        pdir = Path(people_dir)
        if any(f.is_file() and f.suffix.lower() in PEOPLE_IMAGE_EXTENSIONS for f in pdir.iterdir()):
            candidates.append(pdir)
    dirs: list[Path] = []
    seen: set[Path] = set()
    for raw in candidates:
        if not raw:
            continue
        p = Path(raw)
        if p.is_dir() and p.resolve() not in seen:
            seen.add(p.resolve())
            dirs.append(p)
    return dirs


def collect_candidate_image_paths(folder_info: dict[str, Any]) -> list[Path]:
    """Collect all existing candidate image paths for a folder."""
    raw_list = folder_info.get("thumb_paths")
    items: list[Any] = list(raw_list) if isinstance(raw_list, (list, tuple)) else []
    if folder_info.get("thumb_path"):
        items.append(folder_info["thumb_path"])
    candidates: list[Path] = []
    seen: set[Path] = set()
    for item in items:
        if item and (p := Path(str(item))).is_file() and p not in seen:
            seen.add(p)
            candidates.append(p)
    return candidates
