"""JSON persistence helpers for face cluster records."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def load_face_clusters(face_clusters_dir: Path, *, include_ignored: bool = True) -> list[dict[str, Any]]:
    """Load persisted face cluster records ordered by count descending."""
    if not face_clusters_dir.is_dir():
        return []
    records: list[dict[str, Any]] = []
    for jf in sorted(face_clusters_dir.glob("*.json")):
        try:
            data = json.loads(jf.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        items = (
            [data]
            if isinstance(data, dict) and data.get("cluster_id")
            else (
                [it for it in data if isinstance(it, dict) and it.get("cluster_id")] if isinstance(data, list) else []
            )
        )
        for rec in items:
            ignored = bool(rec.get("ignored", False))
            if not include_ignored and ignored:
                continue
            cid = str(rec["cluster_id"])
            media_ids = [str(m) for m in (rec.get("media_ids") or []) if m]
            records.append(
                {
                    "cluster_id": cid,
                    "count": int(rec.get("count", len(media_ids))),
                    "media_ids": media_ids,
                    "label": str(rec.get("label") or ""),
                    "ignored": ignored,
                    "crop_path": str(rec.get("crop_path") or (face_clusters_dir / f"{cid}.jpg")),
                    "url": str(rec.get("url") or f"/api/faces/clusters/{cid}/image"),
                }
            )
    records.sort(key=lambda r: (-int(r["count"]), str(r["cluster_id"])))
    return records


def update_face_cluster(
    face_clusters_dir: Path,
    cluster_id: str,
    *,
    label: str | None = None,
    ignored: bool | None = None,
) -> dict[str, Any] | None:
    """Update `label` and/or `ignored` on a persisted face cluster JSON record."""
    jf = face_clusters_dir / f"{cluster_id}.json"
    if not jf.is_file():
        return None
    try:
        data = json.loads(jf.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if label is not None:
        data["label"] = str(label).strip()
    if ignored is not None:
        data["ignored"] = bool(ignored)
    jf.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data
