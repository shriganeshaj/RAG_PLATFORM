from typing import Optional

import numpy as np
from fastapi import APIRouter, Depends, Query

from app.api.deps import get_metadata_store_dep, get_observability_service_dep
from app.auth.authorization import Identity
from app.api.scoping import readable_collection_ids
from app.auth.deps import authorize_collection, require_ops_access, tenant_scope
from app.auth.rbac import Permission
from app.db.metadata_store import MetadataStore
from app.models.schemas import MetricsSummary
from app.services.observability.observability_service import ObservabilityService

router = APIRouter(prefix="/api/metrics", tags=["metrics"])

# A response is treated as hallucinated when its faithfulness falls below this.
HALLUCINATION_FAITHFULNESS_THRESHOLD = 0.5

# Width of each of the two windows the latency trend compares.
TREND_WINDOW_DAYS = 7


@router.get("/summary", response_model=MetricsSummary)
def metrics_summary(
    # Bounded: a negative LIMIT means "no limit" to SQLite, so an unchecked value
    # lets any manager pull every trace row of the tenant through this endpoint.
    limit: int = Query(default=200, ge=1, le=1000),
    collection_id: Optional[str] = None,
    observability: ObservabilityService = Depends(get_observability_service_dep),
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(require_ops_access),
) -> MetricsSummary:
    # Everything below is confined to the caller's tenant: the traces, the
    # document counts and the chunk statistics.
    tenant = tenant_scope(identity)
    readable = readable_collection_ids(store, identity)
    if collection_id:
        authorize_collection(identity, collection_id, Permission.DOCUMENT_READ, store=store)
        traces = observability.list_traces(limit=limit, collection_id=collection_id)
    else:
        traces = observability.list_traces(limit=limit, collection_ids=readable)
    evaluated = [t for t in traces if t.metrics is not None]

    total = len(evaluated)
    allowed = sum(1 for t in evaluated if t.blocked is False)
    blocked = sum(1 for t in evaluated if t.blocked is True)

    def avg(field: str) -> float:
        if not evaluated:
            return 0.0
        return round(sum(getattr(t.metrics, field) for t in evaluated) / total, 4)

    def percentile(span_name: str, p: int) -> Optional[float]:
        """Compute the Pth percentile latency (ms) for a named span across all traces."""
        values = []
        for t in traces:
            span = t.spans.get(span_name)
            if span and span.end_ts is not None:
                values.append((span.end_ts - span.start_ts) * 1000)
        if not values:
            return None
        return round(float(np.percentile(values, p)), 2)

    # --- Latency trend: the last 7 days against the 7 before ---------------------
    import time as _time

    now = _time.time()
    window = TREND_WINDOW_DAYS * 86400
    recent_traces = [t for t in traces if t.created_at >= now - window]
    previous_traces = [t for t in traces if now - 2 * window <= t.created_at < now - window]

    def window_percentile(group, p: int) -> Optional[float]:
        values = [
            (t.spans["evaluation"].end_ts - t.spans["evaluation"].start_ts) * 1000
            for t in group
            if "evaluation" in t.spans and t.spans["evaluation"].end_ts is not None
        ]
        return round(float(np.percentile(values, p)), 2) if values else None

    # --- Operational tiles ------------------------------------------------
    # Hallucination rate: share of evaluated answers below the faithfulness bar.
    hallucination_rate = (
        round(
            sum(1 for t in evaluated if t.metrics.faithfulness < HALLUCINATION_FAITHFULNESS_THRESHOLD)
            / total,
            4,
        )
        if total else 0.0
    )

    # Average retrieval score: mean of each trace's mean retrieval-span scores.
    per_trace_means = []
    for t in traces:
        span = t.spans.get("retrieval")
        scores = span.data.get("scores") if span else None
        if scores:
            per_trace_means.append(sum(scores) / len(scores))
    avg_retrieval_score = round(sum(per_trace_means) / len(per_trace_means), 4) if per_trace_means else 0.0

    # Document / chunk inventory (global, not window-bounded).
    status_counts = store.count_documents_by_status(tenant_id=tenant)
    indexed_documents = status_counts.get("ready", 0)
    total_documents = sum(status_counts.values())
    failed_documents = status_counts.get("failed", 0)
    error_rate = round(failed_documents / total_documents, 4) if total_documents else 0.0
    _, avg_chunk_size_chars = store.chunk_stats(readable)

    return MetricsSummary(
        total_queries=total,
        allowed=allowed,
        blocked=blocked,
        avg_context_precision=avg("context_precision"),
        avg_context_recall=avg("context_recall"),
        avg_faithfulness=avg("faithfulness"),
        avg_answer_relevance=avg("answer_relevance"),
        avg_hit_rate=avg("hit_rate"),
        avg_mrr=avg("mrr"),
        avg_ndcg=avg("ndcg"),
        block_rate=round(blocked / total, 4) if total else 0.0,
        hallucination_rate=hallucination_rate,
        avg_retrieval_score=avg_retrieval_score,
        indexed_documents=indexed_documents,
        avg_chunk_size_chars=avg_chunk_size_chars,
        error_rate=error_rate,
        p90_retrieval_ms=percentile("retrieval", 90),
        p95_retrieval_ms=percentile("retrieval", 95),
        p90_generation_ms=percentile("generation", 90),
        p95_generation_ms=percentile("generation", 95),
        p90_evaluation_ms=percentile("evaluation", 90),
        p95_evaluation_ms=percentile("evaluation", 95),
        trend_window_days=TREND_WINDOW_DAYS,
        p90_evaluation_ms_recent=window_percentile(recent_traces, 90),
        p95_evaluation_ms_recent=window_percentile(recent_traces, 95),
        p90_evaluation_ms_previous=window_percentile(previous_traces, 90),
        p95_evaluation_ms_previous=window_percentile(previous_traces, 95),
    )
