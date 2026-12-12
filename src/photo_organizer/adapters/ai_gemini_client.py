"""Rate-limited AI classifier with SQLite cache and circuit breaker."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from photo_organizer.adapters.ai_agy_client import (
    DEFAULT_AGY_MODEL,
    classify_with_agy,
    heuristic_classify,
)
from photo_organizer.db import init_db, open_connection


class TokenBucket:
    """Thread-safe token-bucket rate limiter."""

    def __init__(self, capacity: int = 10, refill_per_sec: float = 0.5) -> None:
        self.capacity = float(capacity)
        self.tokens = float(capacity)
        self.refill_per_sec = refill_per_sec
        self.last_ts = time.monotonic()

    def acquire(self) -> bool:
        now = time.monotonic()
        elapsed = max(0.0, now - self.last_ts)
        self.tokens = min(self.capacity, self.tokens + elapsed * self.refill_per_sec)
        self.last_ts = now
        if self.tokens >= 1.0:
            self.tokens -= 1.0
            return True
        return False


def mask_api_key(api_key: str | None) -> str:
    """Mask an API key for safe display in settings responses."""
    if not api_key:
        return ""
    return "****" if len(api_key) <= 4 else f"{'*' * (len(api_key) - 4)}{api_key[-4:]}"


class GeminiClassifier:
    """Optional Antigravity CLI classifier that falls back cleanly to local heuristics."""

    def __init__(
        self,
        db_path: Path,
        api_key: str = "",
        cli_command: str = "agy",
        model: str = DEFAULT_AGY_MODEL,
        transport: Callable[[str], tuple[int, str]] | None = None,
        bucket_capacity: int = 10,
        refill_per_sec: float = 0.5,
    ) -> None:
        self.db_path = db_path
        self._api_key = api_key
        self.cli_command = (cli_command or "agy").strip() or "agy"
        self.model = model or DEFAULT_AGY_MODEL
        self._transport = transport
        self.bucket = TokenBucket(capacity=bucket_capacity, refill_per_sec=refill_per_sec)
        self.consecutive_failures = 0
        self.circuit_open = False
        self.remote_calls = 0
        init_db(self.db_path)

    def get_masked_settings(self) -> dict[str, Any]:
        return {
            "antigravity_cli": self.cli_command,
            "model": self.model,
            "configured": bool(self.cli_command),
            "circuit_open": self.circuit_open,
        }

    def _get_cached(self, cache_key: str) -> str | None:
        conn = open_connection(self.db_path)
        try:
            row = conn.execute("SELECT label FROM ai_cache WHERE cache_key = ?", (cache_key,)).fetchone()
            return str(row["label"]) if row else None
        finally:
            conn.close()

    def _put_cached(self, cache_key: str, kind: str, label: str) -> None:
        conn = open_connection(self.db_path)
        try:
            conn.execute(
                "INSERT OR REPLACE INTO ai_cache (cache_key, kind, label, model, created_at) VALUES (?, ?, ?, ?, ?)",
                (cache_key, kind, label, self.model, datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()
        finally:
            conn.close()

    def _default_transport(self, prompt_key: str) -> tuple[int, str]:
        return (200, classify_with_agy(prompt_key, cli_command=self.cli_command, model=self.model))

    def classify(self, cache_key: str, kind: str = "item") -> str:
        """Classify an item or cluster signature with cache, rate-limit, and heuristic fallback."""
        if (cached := self._get_cached(cache_key)) is not None:
            return cached
        if self.circuit_open or not self.bucket.acquire():
            return heuristic_classify(cache_key)
        self.remote_calls += 1
        status, label = (self._transport or self._default_transport)(cache_key)
        if status in (401, 403, 429) or status >= 500:
            self.consecutive_failures += 1
            if self.consecutive_failures >= 2:
                self.circuit_open = True
            return heuristic_classify(cache_key)
        self.consecutive_failures = 0
        clean = label.strip() or heuristic_classify(cache_key)
        self._put_cached(cache_key, kind, clean)
        return clean

    def classify_batch(
        self,
        keys: list[str],
        *,
        confirmed: bool = False,
        kind: str = "item",
        batch_size: int = 100,
        solo_primer_lote: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Require explicit user confirmation before dispatching a remote AI batch."""
        eff_batch = batch_size if batch_size and batch_size > 0 else 100
        chunks = [keys[i : i + eff_batch] for i in range(0, len(keys), eff_batch)]
        if not confirmed:
            return {
                "requires_confirmation": True,
                "item_count": len(keys),
                "batch_size": eff_batch,
                "total_batches": len(chunks),
                "solo_primer_lote": solo_primer_lote,
                "model": self.model,
                "results": {},
            }
        batches = [
            {
                "batch_index": i + 1,
                "total_batches": len(chunks),
                "label": f"Lote {i + 1} de {len(chunks)}",
                "status": "pendiente",
                "total_items": len(c),
                "processed_items": 0,
                "duplicates_skipped": 0,
                "errors": 0,
                "elapsed_seconds": 0.0,
                "error_message": None,
            }
            for i, c in enumerate(chunks)
        ]
        results: dict[str, str] = {}
        cancelled = False
        for b_idx, chunk in enumerate(chunks):
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            binfo = batches[b_idx]
            cached_chunk = {k: c for k in chunk if (c := self._get_cached(k)) is not None}
            if len(cached_chunk) == len(chunk):
                results.update(cached_chunk)
                binfo["status"], binfo["processed_items"] = "completado", len(chunk)
                continue
            binfo["status"], t0, errors = "en_proceso", time.monotonic(), 0
            for k in chunk:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break
                try:
                    results[k] = self.classify(k, kind=kind)
                    binfo["processed_items"] += 1
                except Exception as exc:  # pragma: no cover
                    errors += 1
                    binfo["errors"], binfo["error_message"] = errors, str(exc)
            binfo["elapsed_seconds"] = round(time.monotonic() - t0, 3)
            binfo["status"] = "error" if errors > 0 and binfo["processed_items"] == 0 else "completado"
            if cancelled or (solo_primer_lote and b_idx == 0 and len(chunks) > 1):
                break
        return {
            "requires_confirmation": False,
            "item_count": len(keys),
            "batch_size": eff_batch,
            "solo_primer_lote": solo_primer_lote,
            "model": self.model,
            "circuit_open": self.circuit_open,
            "cancelled": cancelled,
            "batches": batches,
            "results": results,
        }
