"""Tests for the query rewriting stage and its eval-harness integration."""
from __future__ import annotations

import pytest

from app.models.schemas import RetrievalStrategy, RetrievedChunk
from app.services.evaluation import retrieval_eval as re_eval
from app.services.query_rewriting.rewriter_service import LLMQueryRewriter


# -- Core rewrite behavior -------------------------------------------------

def test_rewrite_returns_rewritten_value():
    rw = LLMQueryRewriter(rewrite_fn=lambda q: "expanded clear query")
    assert rw.rewrite("pricing") == "expanded clear query"


def test_rewrite_empty_input_returns_input():
    rw = LLMQueryRewriter(rewrite_fn=lambda q: "should not be called")
    assert rw.rewrite("   ") == "   "


def test_rewrite_blank_result_falls_back_to_original():
    rw = LLMQueryRewriter(rewrite_fn=lambda q: "   ")
    assert rw.rewrite("original") == "original"


def test_rewrite_exception_falls_back_to_original():
    def boom(q):
        raise RuntimeError("LLM down")

    rw = LLMQueryRewriter(rewrite_fn=boom)
    assert rw.rewrite("original") == "original"


# -- LLM parsing (chat_completion mocked) ---------------------------------

def test_llm_rewrite_parses_json(monkeypatch):
    rw = LLMQueryRewriter()
    monkeypatch.setattr(
        "app.services.query_rewriting.rewriter_service.chat_completion",
        lambda **kw: 'sure: {"rewritten_query": "what is the refund policy"} ok',
    )
    assert rw._llm_rewrite("refund?") == "what is the refund policy"


def test_llm_rewrite_raises_without_json(monkeypatch):
    rw = LLMQueryRewriter()
    monkeypatch.setattr(
        "app.services.query_rewriting.rewriter_service.chat_completion",
        lambda **kw: "no json",
    )
    with pytest.raises(ValueError):
        rw._llm_rewrite("q")


def test_llm_rewrite_raises_without_field(monkeypatch):
    rw = LLMQueryRewriter()
    monkeypatch.setattr(
        "app.services.query_rewriting.rewriter_service.chat_completion",
        lambda **kw: '{"something_else": 1}',
    )
    with pytest.raises(ValueError):
        rw._llm_rewrite("q")


# -- Eval-harness integration ---------------------------------------------

class _RecordingRetriever:
    def __init__(self, results):
        self.results = results
        self.queries: list[str] = []

    def retrieve(self, query, collection_id, top_k, document_id=None, strategy=None):
        self.queries.append(query)
        return self.results[:top_k]


def _chunk(cid, doc="docA"):
    return RetrievedChunk(
        chunk_id=cid, document_id=doc, collection_id="col_1",
        page_number=1, text=cid, score=1.0,
    )


def test_evaluate_strategy_uses_rewritten_query_for_retrieval():
    items = [
        re_eval.BenchmarkItem(
            id="q1", question="it", collection_id="col_1", relevant_document_ids=["docA"]
        )
    ]
    service = _RecordingRetriever([_chunk("c1", "docA")])
    rewriter = LLMQueryRewriter(rewrite_fn=lambda q: f"clarified: {q}")

    re_eval.evaluate_strategy(
        service, items, RetrievalStrategy.HYBRID_RRF, k=5, rewriter=rewriter
    )
    # The retriever saw the rewritten query, not the raw "it".
    assert service.queries == ["clarified: it"]
