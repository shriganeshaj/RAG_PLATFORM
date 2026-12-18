"""
Query rewriting: expand/clarify a user query before retrieval.

Short or ambiguous queries ("how does it work?", "pricing") retrieve poorly
because they lack the terms that match relevant chunks. An LLM rewrite adds
clearly-implied context while preserving intent, improving recall — without
changing what the user actually asked (generation/evaluation still use the
original query).

`QueryRewriter` is a Protocol so a non-LLM rewriter (synonym expansion, a
fine-tuned model) can be swapped in. Robustness: any failure or empty result
falls back to the original query, so rewriting never degrades the request.
"""
from __future__ import annotations

import json
import re
from typing import Callable, Optional, Protocol

from app.core.llm_client import chat_completion
from app.core.logger import get_logger
from app.core.prompts import REWRITE_SYSTEM_PROMPT, REWRITE_TEMPLATE

logger = get_logger(__name__)

RewriteFn = Callable[[str], str]


class QueryRewriter(Protocol):
    def rewrite(self, query: str) -> str: ...


class LLMQueryRewriter:
    """LLM-based rewriter. `rewrite_fn` is injectable for testing."""

    def __init__(self, rewrite_fn: Optional[RewriteFn] = None):
        self._rewrite_fn = rewrite_fn or self._llm_rewrite

    def rewrite(self, query: str) -> str:
        if not query or not query.strip():
            return query
        try:
            rewritten = self._rewrite_fn(query)
        except Exception:
            logger.exception("Query rewrite failed; using original query.")
            return query
        rewritten = (rewritten or "").strip()
        if not rewritten:
            return query
        if rewritten != query:
            logger.debug("Query rewritten: %r -> %r", query, rewritten)
        return rewritten

    def _llm_rewrite(self, query: str) -> str:
        prompt = REWRITE_TEMPLATE.format(query=query)
        raw = chat_completion(
            messages=[
                {"role": "system", "content": REWRITE_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=0.0,
            max_tokens=200,
        )
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            raise ValueError("Rewrite response contained no JSON object.")
        data = json.loads(match.group(0))
        rewritten = data.get("rewritten_query")
        if not isinstance(rewritten, str):
            raise ValueError("Rewrite JSON missing a 'rewritten_query' string.")
        return rewritten


_rewriter: Optional[LLMQueryRewriter] = None


def get_query_rewriter() -> LLMQueryRewriter:
    global _rewriter
    if _rewriter is None:
        _rewriter = LLMQueryRewriter()
    return _rewriter
