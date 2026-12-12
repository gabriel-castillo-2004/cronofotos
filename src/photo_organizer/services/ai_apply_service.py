"""Apply AI rename/merge/split tree suggestions to SQLite staging."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from photo_organizer.db import open_connection, recompute_filenames


def safe_dt(raw: str) -> datetime | None:
    """Parse an ISO timestamp string safely, returning None on invalid input."""
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _apply_split_suggestion(conn: Any, job_id: str, before: str, after_list: Any, touched: set[str]) -> bool:
    if not before or not isinstance(after_list, list):
        return False
    targets = [str(a).strip() for a in after_list if str(a).strip()]
    if len(targets) < 2:
        return False
    rows = conn.execute(
        "SELECT id, captured_at FROM media_items WHERE job_id = ? AND target_folder = ? "
        "ORDER BY COALESCE(captured_at, '') ASC, COALESCE(sha256, '') ASC, source_path ASC",
        (job_id, before),
    ).fetchall()
    if not rows:
        return False
    dts = [safe_dt(str(r["captured_at"])) if r["captured_at"] else None for r in rows]
    gaps = [((dts[i] - dts[i - 1]).total_seconds() if (dts[i] and dts[i - 1]) else 0.0, i) for i in range(1, len(rows))]
    if any(g > 0 for g, _ in gaps):
        splits = sorted(idx for _, idx in sorted(gaps, key=lambda x: (-x[0], x[1]))[: len(targets) - 1])
    else:
        step = max(1, len(rows) // len(targets))
        splits = [step * k for k in range(1, len(targets))]
    bounds = [0, *splits, len(rows)]
    for g_idx, target_f in enumerate(targets):
        chunk = rows[bounds[g_idx] : bounds[g_idx + 1]]
        for r in chunk:
            conn.execute("UPDATE media_items SET target_folder = ? WHERE id = ?", (target_f, r["id"]))
        if chunk:
            touched.add(target_f)
    return True


def apply_ai_tree_suggestions(db_path: Path, job_id: str, suggestions: list[dict[str, Any]]) -> dict[str, Any]:
    """Apply selected rename, merge, and split suggestions cleanly to SQLite staging."""
    conn = open_connection(db_path)
    applied, touched = 0, set()
    try:
        with conn:
            for s in suggestions:
                if not isinstance(s, dict):
                    continue
                stype = str(s.get("type", "")).strip().lower()
                if stype == "rename":
                    b, a = str(s.get("before", "")).strip(), str(s.get("after", "")).strip()
                    if (
                        b
                        and a
                        and b != a
                        and conn.execute(
                            "UPDATE media_items SET target_folder = ? WHERE job_id = ? AND target_folder = ?",
                            (a, job_id, b),
                        ).rowcount
                        > 0
                    ):
                        touched.add(a)
                        applied += 1
                elif stype == "merge" and isinstance(s.get("before"), list) and (a := str(s.get("after", "")).strip()):
                    if any(
                        conn.execute(
                            "UPDATE media_items SET target_folder = ? WHERE job_id = ? AND target_folder = ?",
                            (a, job_id, str(bf).strip()),
                        ).rowcount
                        > 0
                        for bf in s["before"]
                        if str(bf).strip() and str(bf).strip() != a
                    ):
                        touched.add(a)
                        applied += 1
                elif stype == "split" and _apply_split_suggestion(
                    conn, job_id, str(s.get("before", "")).strip(), s.get("after"), touched
                ):
                    applied += 1
            for tf in touched:
                recompute_filenames(conn, job_id, tf)
    finally:
        conn.close()
    return {"status": "ok", "job_id": job_id, "applied": applied}
