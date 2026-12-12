"""SHA-256 library index and portable plan persistence helpers."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

INDEX_FILENAME = "_cronofotos_index.json"
MASTER_INDEX_FILENAME = "master_index.json"
PORTABLE_PLAN_FILENAME = "_cronofotos_plan.json"
MASTER_PLAN_FILENAME = "master_plan.json"
VALID_BATCH_SIZES = (50, 100, 250, 500)
DEFAULT_BATCH_SIZE = 100


def normalize_batch_size(batch_size: int | None) -> int:
    """Return a valid positive batch size, defaulting to 100."""
    if batch_size is None:
        return DEFAULT_BATCH_SIZE
    val = int(batch_size)
    return val if val > 0 else DEFAULT_BATCH_SIZE


def compute_sha256_streaming(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Compute SHA-256 hash using bounded streaming reads."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(chunk_size), b""):
            h.update(chunk)
    return h.hexdigest()


def save_index_file(index_path: Path, index: dict[str, dict[str, Any]]) -> None:
    """Persist a JSON index file atomically."""
    index_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = index_path.parent / f"{index_path.name}.tmp"
    tmp_path.write_text(json.dumps(index, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_path, index_path)


def load_index_file(index_path: Path) -> dict[str, dict[str, Any]]:
    """Load a JSON index file safely, returning an empty dict if missing or invalid."""
    if not index_path.is_file():
        return {}
    try:
        loaded = json.loads(index_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            return {str(k): v for k, v in loaded.items() if isinstance(v, dict)}
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def load_plan_as_index(plan_path: Path) -> dict[str, dict[str, Any]]:
    """Load a _cronofotos_plan.json or master_plan.json file as a SHA-256 index dict."""
    if not plan_path.is_file():
        return {}
    try:
        loaded = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(loaded, dict):
        return {}
    files_obj = loaded.get("files") or loaded.get("sha256_map") or loaded.get("items")
    result: dict[str, dict[str, Any]] = {}
    if isinstance(files_obj, dict):
        for sha, val in files_obj.items():
            if not str(sha).strip():
                continue
            folder = (
                str(val.get("target_folder") or val.get("folder") or "")
                if isinstance(val, dict)
                else (val if isinstance(val, str) else "")
            )
            result[str(sha).strip()] = {"rel_path": folder, "size_bytes": None, "from_plan": True}
    elif isinstance(files_obj, list):
        for item in files_obj:
            if isinstance(item, dict) and str(item.get("sha256") or "").strip():
                folder = str(item.get("target_folder") or item.get("folder") or "")
                result[str(item["sha256"]).strip()] = {"rel_path": folder, "size_bytes": None, "from_plan": True}
    return result


def load_index_or_plan_file(path: Path) -> dict[str, dict[str, Any]]:
    """Load either a CronoFotos index JSON or a portable plan JSON as a SHA-256 index."""
    if not path.is_file():
        return {}
    return load_plan_as_index(path) or load_index_file(path)


def save_library_index(dest_dir: Path, index: dict[str, dict[str, Any]]) -> None:
    """Persist _cronofotos_index.json atomically inside dest_dir."""
    save_index_file(dest_dir / INDEX_FILENAME, index)


def _merge_custom_index_path(merged: dict[str, dict[str, Any]], custom_index_path: str | Path | None) -> None:
    if not custom_index_path or not (raw := str(custom_index_path).strip()):
        return
    cand = Path(raw)
    if cand.is_dir():
        for name in (INDEX_FILENAME, MASTER_INDEX_FILENAME):
            if (cand / name).is_file():
                merged.update(load_index_file(cand / name))
        for name in (PORTABLE_PLAN_FILENAME, MASTER_PLAN_FILENAME):
            if (cand / name).is_file():
                merged.update(load_plan_as_index(cand / name))
    elif cand.is_file():
        merged.update(load_index_or_plan_file(cand))


def load_master_index(
    dest_dir: Path,
    data_dir: Path,
    custom_index_path: str | Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Load and merge historical SHA-256 indexes and plans."""
    merged: dict[str, dict[str, Any]] = {}
    merged.update(load_index_file(data_dir / MASTER_INDEX_FILENAME))
    merged.update(load_plan_as_index(data_dir / MASTER_PLAN_FILENAME))
    merged.update(load_plan_as_index(data_dir / PORTABLE_PLAN_FILENAME))
    _merge_custom_index_path(merged, custom_index_path)

    if dest_dir.exists():
        merged.update(load_library_index(dest_dir))
        plan_file = dest_dir / PORTABLE_PLAN_FILENAME
        if plan_file.is_file():
            for sha, entry in load_plan_as_index(plan_file).items():
                merged.setdefault(sha, entry)
    return merged


def load_library_index(dest_dir: Path) -> dict[str, dict[str, Any]]:
    """Load _cronofotos_index.json and index any pre-existing files in dest_dir."""
    if not dest_dir.exists():
        return {}
    index_path = dest_dir / INDEX_FILENAME
    index = load_index_file(index_path)
    known_paths = {
        str(v.get("rel_path")): (sha, int(v.get("size_bytes", -1)))
        for sha, v in index.items()
        if isinstance(v, dict) and v.get("rel_path")
    }
    ignored = {INDEX_FILENAME, f"{INDEX_FILENAME}.tmp", PORTABLE_PLAN_FILENAME, f"{PORTABLE_PLAN_FILENAME}.tmp"}
    dirty = False
    for existing in sorted(dest_dir.rglob("*")):
        if (
            not existing.is_file()
            or existing.name in ignored
            or existing.suffix == ".tmp"
            or "_Duplicados" in existing.parts
        ):
            continue
        rel = existing.relative_to(dest_dir).as_posix()
        sz = existing.stat().st_size
        prev = known_paths.get(rel)
        if prev is not None and prev[1] == sz:
            continue
        index[compute_sha256_streaming(existing)] = {
            "rel_path": rel,
            "size_bytes": sz,
            "indexed_at": datetime.now(timezone.utc).isoformat(),
        }
        dirty = True
    if dirty or not index_path.is_file():
        save_library_index(dest_dir, index)
    return index
