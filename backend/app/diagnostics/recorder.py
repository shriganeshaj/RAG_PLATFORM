"""Hand a finished (or aborted) trace to the diagnostics store.

Called from `ObservabilityService.finalize_trace` / `abort_trace`: the one place every pipeline path
(linear, streaming, LangGraph, early abstain, guardrail rejection, cancel) already converges, so no
per-stage call site exists to forget. Everything here is best-effort and cheap on the request thread:
derive (pure Python over the in-memory trace) and a non-blocking queue put. A failure is logged at
debug and swallowed; diagnostics can never fail a request.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Optional

from app.core.logger import get_logger
from app.diagnostics.config import get_diag_settings
from app.diagnostics.derive import TraceMeta, derive

logger = get_logger(__name__)

_TENANT_TTL = 60.0
_tenant_cache: dict[str, tuple[float, str]] = {}
_tenant_lock = threading.Lock()


def worker_id() -> str:
    try:
        from app.core import redis_client

        return redis_client.INSTANCE_ID[:12]
    except Exception:  # noqa: BLE001
        return ""


def tenant_of(collection_id: str, metadata_store: Any) -> str:
    """Tenant that owns a collection ('' when unknown). Cached briefly: a collection's tenant never changes."""
    if not collection_id:
        return ""
    now = time.monotonic()
    with _tenant_lock:
        hit = _tenant_cache.get(collection_id)
        if hit and now - hit[0] < _TENANT_TTL:
            return hit[1]
    tenant = ""
    try:
        coll = metadata_store.get_collection(collection_id) if metadata_store is not None else None
        tenant = str(getattr(coll, "tenant_id", "") or "")
    except Exception:  # noqa: BLE001
        logger.debug("tenant lookup failed for %s", collection_id, exc_info=True)
    with _tenant_lock:
        _tenant_cache[collection_id] = (now, tenant)
        if len(_tenant_cache) > 2048:
            _tenant_cache.clear()
    return tenant


def reset_tenant_cache() -> None:
    with _tenant_lock:
        _tenant_cache.clear()


def record_trace(
    trace: Any, *, metadata_store: Any = None, terminal: str = "completed", abort_reason: str = "",
    concurrency: int = 1, ordinal: int = 0, tracker: Any = None,
) -> Optional[dict]:
    """Derive and submit. Returns the payload (tests inspect it); None when disabled or on failure."""
    settings = get_diag_settings()
    if not settings.enabled:
        return None
    try:
        from app.core.llm_ledger import get_ledger

        calls = get_ledger().for_trace(trace.trace_id)
        meta = TraceMeta(
            terminal=terminal, abort_reason=abort_reason, tenant_id=tenant_of(trace.collection_id, metadata_store),
            worker_id=worker_id(), concurrency=max(1, int(concurrency)), ordinal=int(ordinal),
            cold=int(ordinal) < settings.cold_requests,
        )
        derived = derive(trace, calls, meta)
        payload = {
            "summary": derived.summary,
            "stages": [s.as_dict() for s in derived.stages],
            "calls": derived.calls,
            "tenant_id": meta.tenant_id,
        }
        if tracker is None:
            from app.telemetry.tracker import get_tracker

            tracker = get_tracker()
        tracker.track_diagnostic(payload)
        return payload
    except Exception:  # noqa: BLE001 — diagnostics must never fail a request
        logger.debug("diagnostics record failed for %s", getattr(trace, "trace_id", "?"), exc_info=True)
        return None
