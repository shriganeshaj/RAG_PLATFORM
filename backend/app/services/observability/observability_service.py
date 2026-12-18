"""
Observability layer. Local traces (JSONL file + the metadata store's
`traces` table) remain the source of truth for the /api/traces dashboard.
When LANGFUSE_ENABLED=true and keys are configured, every trace/span is
additionally exported to Langfuse via the same calls, so this is a dual
write rather than a replacement:

    from langfuse import Langfuse
    langfuse = Langfuse(public_key=..., secret_key=..., host=...)
    root = langfuse.start_observation(name="chat", as_type="span",
                                       trace_context={"trace_id": ...})
    span = root.start_observation(name="retrieval")
    span.update(output=...); span.end()

No other module imports langfuse directly — everything goes through
ObservabilityService. Every Langfuse call is best-effort: a Langfuse outage
or misconfiguration must never break the chat pipeline, so failures are
logged and swallowed, never raised.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Optional

from app.core.logger import get_logger
from app.db.metadata_store import MetadataStore
from app.core.config import get_settings
from app.core import privacy
from app.core.versions import rag_versions
from app.models.schemas import EvaluationMetrics, ExecutionMode, MCPDecisionResult, Trace, TraceSpan

logger = get_logger(__name__)


def langfuse_available() -> bool:
    """True if the optional langfuse package is importable."""
    try:
        import langfuse  # noqa: F401
        return True
    except Exception:
        return False


class ObservabilityService:
    def __init__(
        self, trace_log_path: str, metadata_store: MetadataStore, langfuse_client: Any = None,
        settings=None,
    ):
        self.trace_log_path = Path(trace_log_path)
        self.trace_log_path.parent.mkdir(parents=True, exist_ok=True)
        self.metadata_store = metadata_store
        # Injectable, and read only for the §27 version bundle stamped on each
        # trace — tests construct this service directly and must not be forced
        # to build a full Settings to do so.
        self.settings = settings or get_settings()
        self._lock = threading.Lock()
        self._active_traces: dict[str, Trace] = {}

        self._langfuse = langfuse_client
        self._lf_roots: dict[str, Any] = {}  # trace_id -> root Langfuse span
        self._lf_spans: dict[str, dict[str, Any]] = {}  # trace_id -> span name -> Langfuse span
        # Diagnostics (app.diagnostics): how busy this worker was when each trace started, and how many
        # traces it had served. Per-process by nature; it is persisted with the trace's stage records.
        self._start_meta: dict[str, tuple[int, int]] = {}  # trace_id -> (concurrency, ordinal)
        self._started_total = 0

    def start_trace(
        self, trace_id: str, query: str, collection_id: str,
        document_id: Optional[str], mode: ExecutionMode,
        user_id: Optional[str] = None,
    ) -> Trace:
        trace = Trace(
            trace_id=trace_id, query=privacy.protect_text(query, self.settings),
            collection_id=collection_id,
            document_id=document_id, mode=mode, user_id=user_id,
            # Captured at the START of the request, not at the end: a config
            # reload mid-request would otherwise stamp the trace with versions
            # that did not produce it.
            versions=rag_versions(self.settings),
        )
        with self._lock:
            self._reap_abandoned_locked()
            self._start_meta[trace_id] = (len(self._active_traces) + 1, self._started_total)
            self._started_total += 1
            self._active_traces[trace_id] = trace

        if self._langfuse is not None:
            try:
                from langfuse.types import TraceContext

                lf_trace_id = self._langfuse.create_trace_id(seed=trace_id)
                root = self._langfuse.start_observation(
                    name="chat",
                    as_type="span",
                    trace_context=TraceContext(trace_id=lf_trace_id),
                    input=privacy.for_langfuse(query, self.settings),
                    metadata={
                        "trace_id": trace_id, "collection_id": collection_id,
                        "document_id": document_id, "mode": mode.value,
                    },
                )
                self._lf_roots[trace_id] = root
                self._lf_spans[trace_id] = {}
            except Exception:
                logger.warning("Langfuse start_trace failed for %s", trace_id, exc_info=True)

        return trace

    def start_span(self, trace_id: str, name: str) -> None:
        trace = self._active_traces.get(trace_id)
        if not trace:
            return
        trace.spans[name] = TraceSpan(name=name, start_ts=time.time())

        root = self._lf_roots.get(trace_id)
        if root is not None:
            try:
                self._lf_spans[trace_id][name] = root.start_observation(name=name)
            except Exception:
                logger.warning("Langfuse start_span(%s) failed for %s", name, trace_id, exc_info=True)

    def end_span(self, trace_id: str, name: str, data: dict[str, Any]) -> None:
        trace = self._active_traces.get(trace_id)
        if not trace or name not in trace.spans:
            return
        span = trace.spans[name]
        span.end_ts = time.time()
        span.data = privacy.protect_span_data(data, self.settings)

        lf_span = self._lf_spans.get(trace_id, {}).pop(name, None)
        if lf_span is not None:
            try:
                lf_span.update(output=privacy.span_data_for_langfuse(data, self.settings), **_langfuse_status(name, data))
                lf_span.end()
            except Exception:
                logger.warning("Langfuse end_span(%s) failed for %s", name, trace_id, exc_info=True)

    #: An in-flight trace older than this was abandoned (its request failed or the client left
    #: before anything finalized it). Finalization is the only thing that removes a trace from
    #: memory, and several failure paths never reach it, so without this the dict (each entry
    #: holding the full prompt) only ever grows.
    ABANDONED_AFTER_SECONDS = 3600.0

    def _reap_abandoned_locked(self) -> None:
        cutoff = time.time() - self.ABANDONED_AFTER_SECONDS
        stale = [tid for tid, t in self._active_traces.items() if t.created_at < cutoff]
        for tid in stale:
            self._active_traces.pop(tid, None)
            self._lf_roots.pop(tid, None)
            self._lf_spans.pop(tid, None)
            getattr(self, "_start_meta", {}).pop(tid, None)
        if stale:
            logger.warning("Dropped %d abandoned in-flight trace(s) older than an hour.", len(stale))

    def persist_pending(self, trace_id: str) -> None:
        """Write the in-flight trace to the durable store now, without an answer.

        Only for work that outlives the request that started it (an async summary).
        The trace otherwise exists only in this process's memory until it is
        finalized, so a restart in between would leave a polling client with a 404
        that never resolves. A persisted stub lets startup recovery finalize it as
        interrupted (MetadataStore.fail_pending_traces) so the client gets an answer.
        """
        with self._lock:
            trace = self._active_traces.get(trace_id)
        if trace is not None:
            try:
                self.metadata_store.upsert_trace(trace)
            except Exception:  # noqa: BLE001 - durability is best effort here
                logger.warning("Could not persist pending trace %s", trace_id, exc_info=True)

    def set_metrics(self, trace_id: str, metrics: EvaluationMetrics) -> None:
        trace = self._active_traces.get(trace_id)
        if trace:
            trace.metrics = metrics

        root = self._lf_roots.get(trace_id)
        if root is not None:
            try:
                for name, value in langfuse_scores(metrics):
                    root.score_trace(name=name, value=value)
            except Exception:
                logger.warning("Langfuse set_metrics failed for %s", trace_id, exc_info=True)

    def set_mcp_decision(self, trace_id: str, decision: MCPDecisionResult) -> None:
        trace = self._active_traces.get(trace_id)
        if trace:
            trace.mcp_decision = decision

        root = self._lf_roots.get(trace_id)
        if root is not None:
            try:
                root.update(metadata={"mcp_decision": decision.model_dump()})
            except Exception:
                logger.warning("Langfuse set_mcp_decision failed for %s", trace_id, exc_info=True)

    def finalize_trace(
        self, trace_id: str, answer: str, blocked: bool, retry_count: int = 0
    ) -> Trace:
        with self._lock:
            trace = self._active_traces.pop(trace_id, None)
        if not trace:
            raise KeyError(f"No active trace {trace_id}")
        trace.answer = privacy.protect_text(answer, self.settings)
        trace.blocked = blocked
        trace.retry_count = retry_count

        self._append_jsonl(trace)
        self.metadata_store.upsert_trace(trace)

        root = self._lf_roots.pop(trace_id, None)
        self._lf_spans.pop(trace_id, None)
        if root is not None:
            try:
                root.update(
                    output=privacy.for_langfuse(answer, self.settings),
                    metadata={"blocked": blocked, "retry_count": retry_count},
                )
                root.end()
            except Exception:
                logger.warning("Langfuse finalize_trace failed for %s", trace_id, exc_info=True)

        self._record_diagnostics(trace, terminal="completed")
        return trace

    def abort_trace(self, trace_id: str, reason: str = "", cancelled: bool = False) -> Optional[Trace]:
        """End a request that died before it could be finalised (an exception, a 5xx).

        Without this, such a trace was never finalised: its stages were lost and the in-flight entry
        sat in memory until the hour-long reaper found it. The failed stage is exactly what an
        operator needs, so it is recorded (stage records only, NOT a row in the `traces` table: no
        answer exists and chat metrics must not count it as one). Idempotent: an unknown or already
        finalised trace returns None.

        `reason` is an exception CLASS name or a short code, never a message (messages can carry data).
        """
        with self._lock:
            trace = self._active_traces.pop(trace_id, None)
        if trace is None:
            return None
        root = self._lf_roots.pop(trace_id, None)
        self._lf_spans.pop(trace_id, None)
        if root is not None:
            try:
                root.update(level="WARNING" if cancelled else "ERROR",
                            status_message=("cancelled" if cancelled else f"aborted: {reason}")[:120])
                root.end()
            except Exception:
                logger.warning("Langfuse abort_trace failed for %s", trace_id, exc_info=True)
        self._record_diagnostics(trace, terminal="cancelled" if cancelled else "aborted", abort_reason=reason)
        return trace

    def is_active(self, trace_id: str) -> bool:
        with self._lock:
            return trace_id in self._active_traces

    def _record_diagnostics(self, trace: Trace, *, terminal: str, abort_reason: str = "") -> None:
        """Best-effort stage-record hand-off (app.diagnostics.recorder); never raises."""
        with self._lock:
            concurrency, ordinal = getattr(self, "_start_meta", {}).pop(trace.trace_id, (1, 0))
        try:
            from app.diagnostics.recorder import record_trace

            record_trace(
                trace, metadata_store=self.metadata_store, terminal=terminal, abort_reason=abort_reason,
                concurrency=concurrency, ordinal=ordinal,
            )
        except Exception:  # noqa: BLE001
            logger.debug("diagnostics hand-off failed for %s", trace.trace_id, exc_info=True)

    def langfuse_trace_url(self, trace_id: str) -> Optional[str]:
        """Deep link from an application trace_id to its Langfuse trace.

        This is the one seam between the analytics dashboard and Langfuse
        (spec §18): the dashboard shows aggregates and links out, rather than
        duplicating prompts, completions or retrieval spans.

        It works because the Langfuse trace id is DERIVED from ours —
        `create_trace_id(seed=trace_id)` in start_trace — so the same seed
        reproduces the same id without storing a second identifier anywhere.

        Returns None when Langfuse is off, unconfigured, or LANGFUSE_PROJECT_ID
        is unset (trace URLs are project-scoped). The dashboard then shows the
        trace_id as plain text instead of a broken link.
        """
        if self._langfuse is None:
            return None
        from app.core.config import get_settings

        settings = get_settings()
        if not settings.langfuse_project_id:
            return None
        try:
            lf_trace_id = self._langfuse.create_trace_id(seed=trace_id)
        except Exception:  # noqa: BLE001 — a broken link must not break a response
            logger.debug("Could not derive Langfuse trace id for %s", trace_id, exc_info=True)
            return None
        host = settings.langfuse_host.rstrip("/")
        return f"{host}/project/{settings.langfuse_project_id}/traces/{lf_trace_id}"

    def get_trace(self, trace_id: str) -> Optional[Trace]:
        return self.metadata_store.get_trace(trace_id)

    def collection_of(self, trace_id: str) -> Optional[str]:
        """Collection a trace belongs to — in-flight traces included, which
        `get_trace` (persisted only) cannot see. Used to authorize acting on a
        trace that has not finished yet."""
        with self._lock:
            active = self._active_traces.get(trace_id)
        if active is not None:
            return active.collection_id
        stored = self.metadata_store.get_trace(trace_id)
        return stored.collection_id if stored else None

    def owner_of(self, trace_id: str) -> Optional[str]:
        """User who started a trace (in-flight included), or None if unknown."""
        with self._lock:
            active = self._active_traces.get(trace_id)
        if active is not None:
            return active.user_id
        stored = self.metadata_store.get_trace(trace_id)
        return stored.user_id if stored else None

    def list_traces(
        self, limit: int = 50, collection_id: Optional[str] = None,
        collection_ids: Optional[list[str]] = None,
    ) -> list[Trace]:
        return self.metadata_store.list_traces(
            limit=limit, collection_id=collection_id, collection_ids=collection_ids,
        )

    def flush(self) -> None:
        """Force-export any batched Langfuse spans. Call on app shutdown so a
        short-lived process doesn't lose the final batch to the exporter's
        interval timer."""
        if self._langfuse is not None:
            try:
                self._langfuse.flush()
            except Exception:
                logger.warning("Langfuse flush failed", exc_info=True)

    def _append_jsonl(self, trace: Trace) -> None:
        with self._lock:
            with open(self.trace_log_path, "a", encoding="utf-8") as f:
                f.write(trace.model_dump_json() + "\n")


def _langfuse_status(name: str, data: dict) -> dict:
    """Langfuse `level` / `status_message` for a span, from the same rules the diagnostics use, so a
    degraded or failed stage is visibly so in Langfuse instead of looking like every healthy one.
    Returns {} for a healthy stage (the observation keeps Langfuse's default level)."""
    try:
        from app.diagnostics.derive import span_status
        from app.diagnostics.stages import StageStatus

        status, reason, _timed_out, _detail = span_status(name, data or {}, True, False)
    except Exception:  # noqa: BLE001 — status is an annotation, never a failure mode
        return {}
    if status in (StageStatus.SUCCESS, StageStatus.SKIPPED):
        return {}
    level = "ERROR" if status == StageStatus.FAILED else "WARNING"
    return {"level": level, "status_message": f"{status.value}: {reason}"[:200]}


def langfuse_scores(metrics: EvaluationMetrics) -> list[tuple[str, Any]]:
    """The (name, value) pairs to send to Langfuse as trace scores.

    Langfuse accepts a number or a string per score. `judge_latency_ms` is a dict of
    per-judge timings, and sending it whole is rejected (a validation error logged
    at ERROR for every answer), so it is flattened to one numeric score per judge
    (`judge_latency_ms.faithfulness`, ...). Anything else it cannot represent is
    skipped rather than sent and refused.
    """
    out: list[tuple[str, Any]] = []
    for name, value in metrics.model_dump().items():
        if value is None:
            continue
        if isinstance(value, dict):
            for key, inner in value.items():
                if isinstance(inner, (int, float)) and not isinstance(inner, bool):
                    out.append((f"{name}.{key}", float(inner)))
        elif isinstance(value, bool):
            out.append((name, 1.0 if value else 0.0))
        elif isinstance(value, (int, float)):
            out.append((name, float(value)))
        elif isinstance(value, str):
            out.append((name, value))
    return out


_observability_service: Optional[ObservabilityService] = None
_warned_langfuse_unavailable = False


def _build_langfuse_client(settings) -> Any:
    """Instantiate the Langfuse client from settings, or return None (with a
    one-time warning) if it's disabled, uninstalled, or unconfigured."""
    global _warned_langfuse_unavailable
    if not settings.langfuse_enabled:
        return None
    if not langfuse_available():
        if not _warned_langfuse_unavailable:
            _warned_langfuse_unavailable = True
            logger.warning(
                "LANGFUSE_ENABLED=true but the langfuse package is not installed "
                "(pip install langfuse)."
            )
        return None
    if not settings.langfuse_public_key or not settings.langfuse_secret_key:
        if not _warned_langfuse_unavailable:
            _warned_langfuse_unavailable = True
            logger.warning(
                "LANGFUSE_ENABLED=true but LANGFUSE_PUBLIC_KEY/LANGFUSE_SECRET_KEY are not set."
            )
        return None

    from langfuse import Langfuse

    return Langfuse(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key,
        host=settings.langfuse_host,
    )


_observability_lock = threading.Lock()


def get_observability_service() -> ObservabilityService:
    """The process-wide service. Construction is locked: this object owns the
    in-flight traces, so two instances (what unsynchronised lazy init yields when
    the first requests arrive together in the threadpool) mean a trace started on
    one is unknown to the other, and finalize_trace raises "No active trace"."""
    global _observability_service
    if _observability_service is None:
        with _observability_lock:
            if _observability_service is None:
                from app.core.config import get_settings
                from app.db.metadata_store import get_metadata_store

                settings = get_settings()
                _observability_service = ObservabilityService(
                    settings.trace_log_path,
                    get_metadata_store(),
                    langfuse_client=_build_langfuse_client(settings),
                )
    return _observability_service
