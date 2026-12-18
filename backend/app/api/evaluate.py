"""
Evaluation comparison endpoint — score one query with BOTH evaluators
(in-house LLM-judge and RAGAS) on the same retrieved context + answer, so the
two can be compared side by side in the UI.

This isolates the *evaluators*: retrieval + generation run once, then both
evaluators score that identical (query, contexts, answer). Divergence on a
metric means one evaluator disagrees with the other — worth investigating.
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import (
    get_generation_service,
    get_metadata_store_dep,
    get_reranker_service,
    get_retrieval_service,
)
from app.auth.authorization import Identity
from app.auth.deps import authorize_collection, require_ops_access
from app.auth.rbac import Permission
from app.core.config import get_settings
from app.core.logger import get_logger
from app.services.ingestion.limits import public_error
from app.db.metadata_store import MetadataStore
from app.models.schemas import (
    EvalCompareLatency,
    EvalCompareRequest,
    EvalCompareResponse,
    MetricComparison,
    RetrievalStrategy,
)
from app.services.evaluation.evaluation_service import EvaluationService
from app.services.generation.generation_service import GenerationService
from app.services.reranking.reranker_service import LLMReranker
from app.services.retrieval.retrieval_service import RetrievalService, run_retrieval
from app.telemetry import EventType, track_event

router = APIRouter(prefix="/api/evaluate", tags=["evaluate"])
logger = get_logger(__name__)

# The four LLM-judged metrics where in-house and RAGAS genuinely differ
# (rank metrics hit_rate/mrr/ndcg are identical — RAGAS reuses the in-house
# ranking judge — so they aren't part of the comparison).
COMPARED_METRICS = ["context_precision", "context_recall", "faithfulness", "answer_relevance"]
AGREE_THRESHOLD = 0.15  # |ragas - inhouse| within this => the evaluators agree


@router.post("/compare", response_model=EvalCompareResponse)
def compare(
    request: EvalCompareRequest,
    store: MetadataStore = Depends(get_metadata_store_dep),
    retrieval: RetrievalService = Depends(get_retrieval_service),
    reranker: LLMReranker = Depends(get_reranker_service),
    generation: GenerationService = Depends(get_generation_service),
    identity: Identity = Depends(require_ops_access),
) -> EvalCompareResponse:
    # Runs both evaluators over live LLM calls: manager and above, and only on a
    # collection the caller's tenant owns.
    scope = authorize_collection(
        identity, request.collection_id, Permission.DOCUMENT_READ, store=store,
    )
    if request.document_id and not scope.allows_document(request.document_id):
        raise HTTPException(status_code=404, detail="Document not found in this collection")

    settings = get_settings()
    top_k = settings.top_k
    strategy = RetrievalStrategy(settings.retrieval_strategy)

    # The one place QUERY_SUBMITTED is emitted: a user query entering the system
    # outside the chat pipeline. Chat has its own richer lifecycle events, so
    # emitting it there too would double-count the same action.
    track_event(EventType.QUERY_SUBMITTED, {
        "source": "evaluate_compare",
        "collection_id": request.collection_id,
        "query_length": len(request.query or ""),
        "has_ground_truth": bool(request.ground_truth),
    })

    t0 = time.perf_counter()

    # Retrieve (+ rerank if enabled) exactly as the live pipeline would, so the
    # evaluated context matches production. Rerank time is counted with retrieval.
    fetch_k = max(top_k, settings.rerank_input_k) if settings.reranking_enabled else top_k
    # `access=scope` is what carries the caller's per-document restrictions into
    # retrieval; without it this endpoint searched every document of the
    # collection, including those the (manager) caller holds no grant on.
    chunks = run_retrieval(
        retrieval, query=request.query, collection_id=request.collection_id,
        top_k=fetch_k, document_id=request.document_id, strategy=strategy, access=scope,
    ).chunks
    if settings.reranking_enabled:
        chunks = reranker.rerank(request.query, chunks, top_k=top_k)
    t_retrieval = time.perf_counter()

    answer, _sources, _prompt = generation.generate(request.query, chunks)
    t_generation = time.perf_counter()

    has_gt = bool(request.ground_truth and request.ground_truth.strip())

    # In-house evaluation (always available).
    inhouse = EvaluationService().evaluate(
        query=request.query, chunks=chunks, answer=answer, ground_truth=request.ground_truth,
    )
    t_inhouse = time.perf_counter()

    # RAGAS evaluation (optional). We call the raw RAGAS runner (not the
    # EvaluationService wrapper) so we can tell which metrics RAGAS *actually
    # computed* from which it silently defaulted — the wrapper bakes in a 0.5
    # fallback that would masquerade as a real, disagreeing score.
    from app.services.evaluation.ragas_eval import ragas_available, run_ragas_single

    ragas_raw: dict | None = None
    ragas_eval_ms: float | None = None
    note = None
    available = ragas_available()
    if available:
        t_ragas_start = time.perf_counter()
        try:
            ragas_raw = run_ragas_single(
                request.query, answer, [c.text for c in chunks],
                request.ground_truth if has_gt else None,
            )
        except Exception as exc:  # noqa: BLE001 — report, don't 500 the comparison
            logger.exception("RAGAS evaluation failed during comparison.")
            available = False
            note = f"RAGAS errored: {public_error(exc)}"
        ragas_eval_ms = round((time.perf_counter() - t_ragas_start) * 1000, 1)
    else:
        note = "RAGAS is not installed. Run: pip install -r requirements/eval.txt"

    if available and not has_gt:
        note = (
            "No ground-truth answer provided. Faithfulness and Answer Relevance are "
            "reference-free and compared directly; Context Precision/Recall need a "
            "ground-truth answer to compute in RAGAS, so they are shown as not comparable."
        )

    rows = _build_rows(inhouse, ragas_raw, has_gt)
    ragas_metrics = _ragas_metrics_view(inhouse, ragas_raw) if ragas_raw is not None else None

    latency = EvalCompareLatency(
        retrieval_ms=round((t_retrieval - t0) * 1000, 1),
        generation_ms=round((t_generation - t_retrieval) * 1000, 1),
        inhouse_eval_ms=round((t_inhouse - t_generation) * 1000, 1),
        ragas_eval_ms=ragas_eval_ms,
        total_ms=round((time.perf_counter() - t0) * 1000, 1),
    )

    return EvalCompareResponse(
        query=request.query, answer=answer, ragas_available=available,
        inhouse=inhouse, ragas=ragas_metrics, rows=rows, note=note,
        ground_truth_provided=has_gt, latency=latency,
    )


# RAGAS result-dict key for each compared metric (in-house metric name -> RAGAS key).
_RAGAS_KEY = {
    "faithfulness": "faithfulness",
    "answer_relevance": "answer_relevancy",
    "context_precision": "context_precision",
    "context_recall": "context_recall",
}


def _num(x) -> float | None:
    """Coerce to a clamped [0,1] float, or None if missing/NaN — so 'not computed'
    stays distinguishable from a real score."""
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    if f != f:  # NaN
        return None
    return max(0.0, min(1.0, f))


def _build_rows(inhouse, raw: dict | None, has_gt: bool) -> list[MetricComparison]:
    """Build one comparison row per metric. A row is `comparable` only when BOTH
    sides produced a real, like-for-like number; otherwise it carries a `note`
    explaining why (rather than a fabricated 0.5 that reads as a divergence)."""
    rows: list[MetricComparison] = []
    for metric in COMPARED_METRICS:
        ih = round(float(getattr(inhouse, metric)), 4)

        if raw is None:  # RAGAS unavailable / errored — in-house only.
            rows.append(MetricComparison(metric=metric, inhouse=ih))
            continue

        # Precision & recall are reference-based in RAGAS: without a ground-truth
        # answer they simply cannot be computed, so don't invent a comparison.
        if metric in ("context_precision", "context_recall") and not has_gt:
            rows.append(MetricComparison(
                metric=metric, inhouse=ih,
                note="Needs a ground-truth answer for RAGAS to compute this.",
            ))
            continue

        rg = _num(raw.get(_RAGAS_KEY[metric]))
        if rg is None:  # RAGAS was asked but returned nothing usable (NaN/parse fail).
            rows.append(MetricComparison(
                metric=metric, inhouse=ih,
                note="RAGAS could not compute this metric on this item.",
            ))
            continue

        delta = round(rg - ih, 4)
        rows.append(MetricComparison(
            metric=metric, inhouse=ih, ragas=round(rg, 4),
            delta=delta, agree=abs(delta) <= AGREE_THRESHOLD, comparable=True,
        ))
    return rows


def _ragas_metrics_view(inhouse, raw: dict):
    """Populate the response.ragas EvaluationMetrics for completeness (traces/
    debugging). Uncomputed judged metrics mirror in-house so the object is valid;
    the authoritative, honest comparison lives in `rows`."""
    from app.models.schemas import EvaluationMetrics

    def pick(key, fallback):
        v = _num(raw.get(key))
        return v if v is not None else fallback

    return EvaluationMetrics(
        context_precision=pick("context_precision", inhouse.context_precision),
        context_recall=pick("context_recall", inhouse.context_recall),
        faithfulness=pick("faithfulness", inhouse.faithfulness),
        answer_relevance=pick("answer_relevancy", inhouse.answer_relevance),
        hit_rate=inhouse.hit_rate, mrr=inhouse.mrr, ndcg=inhouse.ndcg,
    )
