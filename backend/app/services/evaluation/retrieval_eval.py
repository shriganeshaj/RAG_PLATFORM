"""
Offline retrieval evaluation harness.

Unlike evaluation_service.py (online, LLM-judged, per-request), this module
computes *deterministic* IR metrics against a benchmark of QA pairs with
KNOWN relevant documents/chunks. It exists to answer "which retrieval
strategy / k is best for my data?" reproducibly — no LLM in the loop.

Metrics (binary relevance) at cutoff k:
  - recall@k      : fraction of all relevant items found in the top-k
  - precision@k   : fraction of the top-k that are relevant
  - hit_rate@k    : 1 if any relevant item is in the top-k, else 0
  - mrr@k         : reciprocal rank of the first relevant item in the top-k
  - ndcg@k        : rank-discounted gain vs. the ideal ordering
  - map@k         : average precision at the ranks where relevant items appear

Relevance granularity is inferred per benchmark item:
  - relevant_chunk_ids present    -> evaluate at CHUNK level
  - else relevant_document_ids    -> collapse retrieved chunks to unique
                                     documents (best rank wins) and evaluate
                                     at DOCUMENT level (the practical default,
                                     since chunk ids are only known after
                                     ingestion).
"""
from __future__ import annotations

import math
from typing import Optional, Protocol

from pydantic import BaseModel, model_validator

from app.models.schemas import RetrievalStrategy, RetrievedChunk

METRIC_KEYS = ["recall", "precision", "hit_rate", "mrr", "ndcg", "map"]


# ---------------------------------------------------------------------------
# Pure metric functions: ranked_ids (best-first) + relevant set + cutoff k
# ---------------------------------------------------------------------------

def _hits(ranked_ids: list[str], relevant: set[str], k: int) -> list[int]:
    return [1 if rid in relevant else 0 for rid in ranked_ids[:k]]


def recall_at_k(ranked_ids: list[str], relevant: set[str], k: int) -> float:
    if not relevant:
        return 0.0
    return sum(_hits(ranked_ids, relevant, k)) / len(relevant)


def precision_at_k(ranked_ids: list[str], relevant: set[str], k: int) -> float:
    if k <= 0:
        return 0.0
    # Divide by k (not by len retrieved) so under-retrieval is penalized.
    return sum(_hits(ranked_ids, relevant, k)) / k


def hit_rate_at_k(ranked_ids: list[str], relevant: set[str], k: int) -> float:
    return 1.0 if sum(_hits(ranked_ids, relevant, k)) > 0 else 0.0


def mrr_at_k(ranked_ids: list[str], relevant: set[str], k: int) -> float:
    for i, hit in enumerate(_hits(ranked_ids, relevant, k)):
        if hit:
            return 1.0 / (i + 1)
    return 0.0


def ndcg_at_k(ranked_ids: list[str], relevant: set[str], k: int) -> float:
    hits = _hits(ranked_ids, relevant, k)
    dcg = sum(hit / math.log2(i + 2) for i, hit in enumerate(hits))
    ideal_hits = min(len(relevant), k)
    idcg = sum(1.0 / math.log2(i + 2) for i in range(ideal_hits))
    return dcg / idcg if idcg > 0 else 0.0


def average_precision_at_k(ranked_ids: list[str], relevant: set[str], k: int) -> float:
    if not relevant:
        return 0.0
    hits = _hits(ranked_ids, relevant, k)
    running_relevant = 0
    precision_sum = 0.0
    for i, hit in enumerate(hits):
        if hit:
            running_relevant += 1
            precision_sum += running_relevant / (i + 1)
    denom = min(len(relevant), k)
    return precision_sum / denom if denom > 0 else 0.0


def compute_all_metrics(ranked_ids: list[str], relevant: set[str], k: int) -> dict[str, float]:
    return {
        "recall": recall_at_k(ranked_ids, relevant, k),
        "precision": precision_at_k(ranked_ids, relevant, k),
        "hit_rate": hit_rate_at_k(ranked_ids, relevant, k),
        "mrr": mrr_at_k(ranked_ids, relevant, k),
        "ndcg": ndcg_at_k(ranked_ids, relevant, k),
        "map": average_precision_at_k(ranked_ids, relevant, k),
    }


# ---------------------------------------------------------------------------
# Benchmark / report models
# ---------------------------------------------------------------------------

class BenchmarkItem(BaseModel):
    id: str
    question: str
    collection_id: str
    relevant_chunk_ids: list[str] = []
    relevant_document_ids: list[str] = []
    answer: Optional[str] = None  # reserved for future answer-quality eval

    @model_validator(mode="after")
    def _require_some_relevance(self) -> "BenchmarkItem":
        if not self.relevant_chunk_ids and not self.relevant_document_ids:
            raise ValueError(
                f"Benchmark item {self.id!r} must list relevant_chunk_ids "
                "or relevant_document_ids."
            )
        return self


class QueryEvalResult(BaseModel):
    id: str
    level: str  # "chunk" | "document"
    num_relevant: int
    num_retrieved: int
    metrics: dict[str, float]


class StrategyEvalReport(BaseModel):
    strategy: str
    k: int
    num_queries: int
    mean_metrics: dict[str, float]
    per_query: list[QueryEvalResult] = []


# ---------------------------------------------------------------------------
# Relevance resolution + runner
# ---------------------------------------------------------------------------

def resolve_relevance(
    item: BenchmarkItem, retrieved: list[RetrievedChunk]
) -> tuple[list[str], set[str], str]:
    """Map an item + retrieved chunks to (ranked_ids, relevant_set, level)."""
    if item.relevant_chunk_ids:
        ranked = [c.chunk_id for c in retrieved]
        return ranked, set(item.relevant_chunk_ids), "chunk"

    # Document level: collapse to unique document_ids, keeping best rank.
    ranked = []
    seen: set[str] = set()
    for c in retrieved:
        if c.document_id not in seen:
            seen.add(c.document_id)
            ranked.append(c.document_id)
    return ranked, set(item.relevant_document_ids), "document"


def evaluate_query(item: BenchmarkItem, retrieved: list[RetrievedChunk], k: int) -> QueryEvalResult:
    ranked, relevant, level = resolve_relevance(item, retrieved)
    return QueryEvalResult(
        id=item.id,
        level=level,
        num_relevant=len(relevant),
        num_retrieved=len(ranked),
        metrics=compute_all_metrics(ranked, relevant, k),
    )


class _Retriever(Protocol):
    def retrieve(
        self, query: str, collection_id: str, top_k: int,
        document_id: Optional[str] = None, strategy: Optional[RetrievalStrategy] = None,
    ) -> list[RetrievedChunk]: ...


class _Reranker(Protocol):
    def rerank(
        self, query: str, chunks: list[RetrievedChunk], top_k: Optional[int] = None
    ) -> list[RetrievedChunk]: ...


class _Rewriter(Protocol):
    def rewrite(self, query: str) -> str: ...


def evaluate_strategy(
    service: _Retriever,
    items: list[BenchmarkItem],
    strategy: RetrievalStrategy,
    k: int,
    include_per_query: bool = True,
    reranker: Optional[_Reranker] = None,
    rerank_input_k: Optional[int] = None,
    rewriter: Optional[_Rewriter] = None,
    label: Optional[str] = None,
) -> StrategyEvalReport:
    """Run every benchmark item through one strategy and aggregate the metrics.

    If `rewriter` is given, each question is rewritten before retrieval.
    If `reranker` is given, retrieval over-fetches `rerank_input_k` candidates
    (default 4*k), the reranker re-orders them, and the top-k is scored — this
    is how you measure retrieval quality before vs. after each stage.
    """
    fetch_k = (rerank_input_k or max(k, 4 * k)) if reranker else k
    per_query: list[QueryEvalResult] = []
    for item in items:
        search_query = rewriter.rewrite(item.question) if rewriter is not None else item.question
        retrieved = service.retrieve(
            query=search_query,
            collection_id=item.collection_id,
            top_k=fetch_k,
            strategy=strategy,
        )
        if reranker is not None:
            retrieved = reranker.rerank(search_query, retrieved, top_k=k)
        per_query.append(evaluate_query(item, retrieved, k))

    mean_metrics = _mean_metrics(per_query)
    return StrategyEvalReport(
        strategy=label or strategy.value,
        k=k,
        num_queries=len(per_query),
        mean_metrics=mean_metrics,
        per_query=per_query if include_per_query else [],
    )


def collect_contexts(
    service: _Retriever,
    items: list[BenchmarkItem],
    strategy: RetrievalStrategy,
    k: int,
    reranker: Optional[_Reranker] = None,
    rerank_input_k: Optional[int] = None,
) -> list[list[str]]:
    """Return the retrieved chunk TEXTS per item (for RAGAS, which scores the
    actual context content rather than document ids)."""
    fetch_k = (rerank_input_k or max(k, 4 * k)) if reranker else k
    contexts: list[list[str]] = []
    for item in items:
        retrieved = service.retrieve(
            query=item.question, collection_id=item.collection_id,
            top_k=fetch_k, strategy=strategy,
        )
        if reranker is not None:
            retrieved = reranker.rerank(item.question, retrieved, top_k=k)
        contexts.append([c.text for c in retrieved[:k]])
    return contexts


def compare_strategies(
    service: _Retriever,
    items: list[BenchmarkItem],
    strategies: list[RetrievalStrategy],
    k: int,
    include_per_query: bool = False,
) -> list[StrategyEvalReport]:
    return [
        evaluate_strategy(service, items, s, k, include_per_query=include_per_query)
        for s in strategies
    ]


def _mean_metrics(results: list[QueryEvalResult]) -> dict[str, float]:
    if not results:
        return {key: 0.0 for key in METRIC_KEYS}
    return {
        key: round(sum(r.metrics[key] for r in results) / len(results), 4)
        for key in METRIC_KEYS
    }


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def format_comparison_table(reports: list[StrategyEvalReport]) -> str:
    """Render a fixed-width comparison table (strategies as rows)."""
    if not reports:
        return "(no results)"
    k = reports[0].k
    header = f"{'strategy':<18}" + "".join(f"{key + '@' + str(k):>12}" for key in METRIC_KEYS)
    lines = [header, "-" * len(header)]
    for r in reports:
        row = f"{r.strategy:<18}" + "".join(f"{r.mean_metrics[key]:>12.4f}" for key in METRIC_KEYS)
        lines.append(row)
    lines.append("")
    lines.append(f"queries evaluated: {reports[0].num_queries}")
    return "\n".join(lines)
