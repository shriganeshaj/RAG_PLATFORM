"""Reranking that cannot silently drop one side of a decomposed question.

`LLMReranker.rerank(query, chunks, top_k)` scores every candidate against the
question and keeps the best `top_k`, discarding anything under a minimum score.
For an ordinary question that is exactly right. For a question that was
decomposed into several required pieces (see retrieval/subqueries.py) it is not:
the pieces are scored against ONE sentence, so a perfectly good chunk for the
less prominent subject can lose to weaker chunks for the dominant one and vanish.

This wrapper keeps the reranker unchanged and fixes the trim. It asks the
reranker for the whole scored list (no `top_k`), then trims with
`select_with_coverage`, which guarantees every required piece that has ANY
relevant candidate keeps one. Chunks the reranker's own minimum-score filter
dropped are available as a reserve for that purpose only.

Both orchestrators (linear `chat.py` and the LangGraph `rerank_node`) call this,
so they cannot disagree about which evidence survives.
"""
from __future__ import annotations

from typing import Optional

from app.core.config import get_settings
from app.models.schemas import RetrievedChunk
from app.services.retrieval.coverage import ATTACHED_VIA, CoverageReport, required_ids, select_with_coverage


def rerank_with_coverage(
    reranker, query: str, chunks: list[RetrievedChunk], top_k: int, settings=None,
) -> tuple[list[RetrievedChunk], Optional[CoverageReport]]:
    """Returns (final chunks, coverage report or None for an ordinary question)."""
    required = required_ids(chunks)
    if not required:
        return reranker.rerank(query, chunks, top_k=top_k), None

    settings = settings or get_settings()
    reranked = reranker.rerank(query, chunks, top_k=None)

    stats = getattr(reranker, "last_stats", None)
    calibrated = bool(
        stats is not None and getattr(stats, "scored", 0) > 0 and not getattr(stats, "fallbacks", [])
    )
    kept_ids = {c.chunk_id for c in reranked}
    reserve = [c for c in chunks if c.chunk_id not in kept_ids and c.retrieved_via not in ATTACHED_VIA]
    # A reserve chunk's score is the reranker's verdict only if it was scored; an
    # unscored (overflow) candidate still carries its fusion score, which cannot
    # clear a calibrated relevance floor, so it is correctly not "relevant".
    final, report = select_with_coverage(
        reranked, limit=top_k, required=required, reserve=reserve,
        min_score=float(getattr(settings, "coverage_min_score", 0.1)),
        rank_is_score=not calibrated,
    )
    # `last_stats.final_count` was set for the untrimmed list; report the real one.
    if stats is not None:
        stats.final_count = len(final)
    return final, report
