"""Response-shaping helpers that sit around the core RAG pipeline.

Two product-grade behaviours live here so the sync, async, streaming and
LangGraph paths share one implementation rather than each growing its own:

* the low-relevance guardrail — refuse up front when retrieval found nothing
  good enough to answer from, instead of generating and hoping the MCP gate
  catches the hallucination afterwards;
* suggested follow-up questions.
"""
from __future__ import annotations

import json
from typing import Optional

from app.core.llm_client import chat_completion
from app.core.logger import get_logger
from app.core.prompts import FOLLOWUP_SYSTEM_PROMPT, FOLLOWUP_USER_PROMPT_TEMPLATE

logger = get_logger(__name__)

NO_ANSWER_MESSAGE = (
    "I couldn't find sufficient information in the knowledge base to answer this securely. "
    "Try rephrasing the question, or check that the relevant document has been uploaded."
)
NO_ANSWER_REASON = "low_retrieval_relevance"


def retrieval_top_score(chunks) -> Optional[float]:
    return max((c.score for c in chunks), default=None)


def should_abstain(chunks, settings, scores_are_calibrated: bool) -> tuple[bool, Optional[float]]:
    """Return (abstain, best_score).

    No chunks at all always abstains. The score threshold is only applied when
    `scores_are_calibrated` — i.e. the reranker produced 0-1 relevance scores.
    Raw retrieval scores (RRF, BM25, cosine) live on different scales, so
    comparing them to one threshold would refuse good answers.
    """
    if not getattr(settings, "low_relevance_guardrail_enabled", True):
        return False, retrieval_top_score(chunks)
    if not chunks:
        return True, None
    best = retrieval_top_score(chunks)
    threshold = getattr(settings, "min_retrieval_relevance", 0.0)
    if scores_are_calibrated and threshold > 0 and best is not None and best < threshold:
        return True, best
    return False, best


def reranker_scored(reranker) -> bool:
    """True when the last rerank call produced real scores (no fallback)."""
    stats = getattr(reranker, "last_stats", None)
    if stats is None:
        return False
    return getattr(stats, "scored", 0) > 0 and not getattr(stats, "fallbacks", [])


def generate_followups(query: str, answer: str, settings) -> list[str]:
    """2-3 short follow-up questions grounded in the question and answer.
    Never raises: suggestions are a nicety and must not fail a chat turn."""
    if not getattr(settings, "followup_suggestions_enabled", True):
        return []
    if not (answer or "").strip():
        return []
    try:
        raw = chat_completion(
            messages=[
                {"role": "system", "content": FOLLOWUP_SYSTEM_PROMPT},
                {"role": "user", "content": FOLLOWUP_USER_PROMPT_TEMPLATE.format(
                    query=query, answer=answer[:3000],
                )},
            ],
            temperature=0.4,
            max_tokens=150,
        )
        text = (raw or "").strip()
        if text.startswith("```"):
            text = text.strip("`").removeprefix("json").strip()
        items = json.loads(text).get("followups", [])
        n = max(1, int(getattr(settings, "followup_suggestions_count", 3)))
        out = [s.strip() for s in items if isinstance(s, str) and s.strip()]
        return out[:n]
    except Exception:  # noqa: BLE001
        logger.warning("Follow-up suggestion generation failed.", exc_info=True)
        return []
