"""Retention: stop the platform keeping data forever by accident.

Several stores grow without bound unless something prunes them: the trace table
and `traces.jsonl` (full questions and answers), the summary and embedding
caches, the audit log, telemetry. Each has a retention setting; `0` means keep
forever, and every default is 0 on purpose: deleting a customer's data because an
upgrade shipped a new default is worse than keeping it. The scheduler logs which
stores are unbounded so the choice is visible instead of accidental.

    TRACE_RETENTION_DAYS            traces table + traces.jsonl
    SUMMARY_CACHE_RETENTION_DAYS    cached LLM summary calls + resolved failures
    EMBEDDING_CACHE_RETENTION_DAYS  cached embeddings
    AUDIT_RETENTION_DAYS            audit events (see audit.purge_before)
    TELEMETRY_RETENTION_DAYS        analytics rows (existing)
    UPLOAD_RETENTION_DAYS           raw uploaded source files (existing)

It runs at startup and then every RETENTION_INTERVAL_HOURS (default 24), on a
daemon thread, so a long-running server actually honours the window instead of
only the day it was restarted. Each purge is independent and best-effort: one
failing store never stops the others.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from app.core.logger import get_logger

logger = get_logger(__name__)

DAY = 86400.0


def purge_jsonl_before(path: str | Path, cutoff_epoch: float) -> int:
    """Drop lines of a JSONL trace log older than `cutoff_epoch` (by their
    `created_at`). Rewrites atomically so a crash cannot truncate the log, and
    keeps lines it cannot parse rather than destroying data it does not understand."""
    p = Path(path)
    if not p.exists():
        return 0
    kept: list[str] = []
    removed = 0
    with p.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                created = float(json.loads(line).get("created_at", cutoff_epoch))
            except (ValueError, TypeError):
                kept.append(line if line.endswith("\n") else line + "\n")
                continue
            if created < cutoff_epoch:
                removed += 1
            else:
                kept.append(line if line.endswith("\n") else line + "\n")
    if removed:
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text("".join(kept), encoding="utf-8")
        os.replace(tmp, p)
    return removed


def purge_jsonl_matching(path: str | Path, collection_id: str = "", document_id: str = "") -> int:
    """Drop lines of the JSONL trace log that belong to a deleted collection or were
    pinned to a deleted document. The same atomic rewrite as purge_jsonl_before; lines
    it cannot parse are kept."""
    p = Path(path)
    if not p.exists() or not (collection_id or document_id):
        return 0
    kept: list[str] = []
    removed = 0
    with p.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                kept.append(line if line.endswith("\n") else line + "\n")
                continue
            if (collection_id and row.get("collection_id") == collection_id) or (
                document_id and row.get("document_id") == document_id
            ):
                removed += 1
            else:
                kept.append(line if line.endswith("\n") else line + "\n")
    if removed:
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text("".join(kept), encoding="utf-8")
        os.replace(tmp, p)
    return removed


def _days(settings, name: str) -> float:
    try:
        return float(getattr(settings, name, 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def run_retention(settings, now: Optional[float] = None) -> dict:
    """Apply every configured window once. Returns what was removed per store."""
    now = now if now is not None else time.time()
    out: dict[str, int] = {}

    def attempt(name: str, fn: Callable[[], int]) -> None:
        try:
            out[name] = int(fn())
        except Exception:  # noqa: BLE001 - one store failing must not stop the rest
            logger.warning("Retention purge of %s failed.", name, exc_info=True)
            out[name] = -1

    days = _days(settings, "trace_retention_days")
    if days > 0:
        cutoff = now - days * DAY

        def traces() -> int:
            from app.db.metadata_store import get_metadata_store

            n = get_metadata_store().delete_traces_before(cutoff)
            n += purge_jsonl_before(getattr(settings, "trace_log_path", "./data/traces.jsonl"), cutoff)
            return n

        attempt("traces", traces)

    days = _days(settings, "summary_cache_retention_days")
    if days > 0:
        cutoff = now - days * DAY

        def summaries() -> int:
            from app.services.summarization.summary_cache import purge_cache_older_than

            return purge_cache_older_than(settings.summary_cache_path, cutoff)

        attempt("summary_cache", summaries)

    days = _days(settings, "embedding_cache_retention_days")
    if days > 0:
        cutoff = now - days * DAY

        def embeddings() -> int:
            from app.db.metadata_store import get_metadata_store

            return get_metadata_store().delete_embedding_cache_before(cutoff)

        attempt("embedding_cache", embeddings)

    days = _days(settings, "audit_retention_days")
    if days > 0:
        from datetime import datetime, timedelta, timezone

        cutoff_dt = datetime.fromtimestamp(now, tz=timezone.utc) - timedelta(days=days)

        def audit_log() -> int:
            from app import audit

            return audit.purge_before(cutoff_dt)

        attempt("audit", audit_log)

    return out


def unbounded_stores(settings) -> list[str]:
    """Stores with no retention window configured, for the startup notice."""
    names = {
        "traces (full questions and answers)": "trace_retention_days",
        "summary cache": "summary_cache_retention_days",
        "embedding cache": "embedding_cache_retention_days",
        "audit log": "audit_retention_days",
        "telemetry": "telemetry_retention_days",
        "raw uploads": "upload_retention_days",
    }
    return [label for label, key in names.items() if _days(settings, key) <= 0]


class RetentionScheduler:
    """Runs `run_retention` (plus any extra callables, e.g. the telemetry and
    upload purges that live in main.py) now and then every interval."""

    def __init__(self, settings, extra: Optional[list[Callable[[], None]]] = None):
        self.settings = settings
        self.extra = extra or []
        self.interval = max(0.05, float(getattr(settings, "retention_interval_hours", 24))) * 3600.0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.last_result: dict = {}

    def run_once(self) -> dict:
        self.last_result = run_retention(self.settings)
        for fn in self.extra:
            try:
                fn()
            except Exception:  # noqa: BLE001
                logger.warning("Extra retention task failed.", exc_info=True)
        removed = {k: v for k, v in self.last_result.items() if v}
        if removed:
            logger.info("Retention purge removed: %s", removed)
        return self.last_result

    def start(self) -> None:
        if self._thread is not None:
            return
        open_ended = unbounded_stores(self.settings)
        if open_ended:
            logger.info(
                "No retention window set for: %s. Data in these stores is kept until you "
                "set the matching *_RETENTION_DAYS (0 = forever).", ", ".join(open_ended),
            )

        def loop() -> None:
            while True:
                try:
                    self.run_once()
                except Exception:  # noqa: BLE001
                    logger.warning("Retention run failed.", exc_info=True)
                if self._stop.wait(self.interval):
                    return

        self._thread = threading.Thread(target=loop, name="retention", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
