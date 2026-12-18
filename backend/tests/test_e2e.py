"""
End-to-end integration test of the /api/chat orchestration.

Uses FastAPI dependency_overrides to inject offline fakes for the heavy
stages (retrieval, generation, evaluation, observability), exercising the real
chat.py wiring, MCP gate, and response contract without any network calls.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.services.response.enrichment import NO_ANSWER_MESSAGE
from app.main import app
from app.models.schemas import (
    EvaluationMetrics,
    RetrievedChunk,
    SourceAttribution,
)
from app.services.generation.generation_service import GROUNDED_FALLBACK, GenerationService


# -- Fakes -----------------------------------------------------------------

class _FakeStore:
    def get_collection(self, collection_id):
        return {"id": collection_id}  # truthy => collection exists


class _FakeObservability:
    def start_trace(self, **kw): pass
    def start_span(self, *a, **kw): pass
    def end_span(self, *a, **kw): pass
    def set_metrics(self, *a, **kw): pass
    def set_mcp_decision(self, *a, **kw): pass
    def finalize_trace(self, *a, **kw): pass


class _FakeRetrieval:
    def __init__(self, chunks):
        self._chunks = chunks

    def retrieve(self, query, collection_id, top_k, document_id=None, strategy=None):
        return list(self._chunks)


class _FakeGeneration:
    def generate(self, query, chunks, **kwargs):
        sources = [
            SourceAttribution(
                document_id=c.document_id, page_number=c.page_number,
                chunk_id=c.chunk_id, snippet=c.text[:50],
            )
            for c in chunks
        ]
        return "Grounded answer [1].", sources, "PROMPT"


class _FakeEvaluation:
    def __init__(self, metrics):
        self._metrics = metrics

    def evaluate(self, query, chunks, answer, ground_truth=None, evidence=None):
        return self._metrics


class _FakeRewriter:
    def rewrite(self, query):
        return query  # identity — no network


class _FakeSpellCorrector:
    def correct(self, query, known_word=None):
        return query  # identity — no network


class _FakeReranker:
    def rerank(self, query, chunks, top_k=None):
        return chunks if top_k is None else chunks[:top_k]


def _passing_metrics():
    return EvaluationMetrics(
        context_precision=1.0, context_recall=1.0, faithfulness=1.0,
        answer_relevance=1.0, hit_rate=1.0, mrr=1.0, ndcg=1.0,
    )


def _chunk(cid):
    return RetrievedChunk(
        chunk_id=cid, document_id="doc_1", collection_id="col_1",
        page_number=1, text=f"some grounded context {cid}", score=0.9,  # distinct: identical text in one document is deduplicated by the context guardrail
    )


@pytest.fixture
def client():
    yield TestClient(app)
    app.dependency_overrides.clear()


def _wire(chunks, generation=None, metrics=None):
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: _FakeStore()
    app.dependency_overrides[deps.get_observability_service_dep] = lambda: _FakeObservability()
    app.dependency_overrides[deps.get_spell_corrector_service] = lambda: _FakeSpellCorrector()
    app.dependency_overrides[deps.get_query_rewriter_service] = lambda: _FakeRewriter()
    app.dependency_overrides[deps.get_retrieval_service] = lambda: _FakeRetrieval(chunks)
    app.dependency_overrides[deps.get_reranker_service] = lambda: _FakeReranker()
    app.dependency_overrides[deps.get_generation_service] = lambda: generation or _FakeGeneration()
    app.dependency_overrides[deps.get_evaluation_service] = lambda: _FakeEvaluation(metrics or _passing_metrics())


# -- Tests -----------------------------------------------------------------

def test_chat_happy_path_returns_grounded_answer_with_sources(client):
    """mode=sync explicitly: ChatRequest defaults to async (evaluation runs
    in the background) since Phase 23's latency work, but this test checks
    that the IMMEDIATE response body carries metrics/blocked, which only
    the synchronous contract guarantees."""
    _wire([_chunk("c1"), _chunk("c2")])
    resp = client.post("/api/chat", json={"query": "what is X?", "collection_id": "col_1", "mode": "sync"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["blocked"] is False
    assert body["answer"] == "Grounded answer [1]."
    assert len(body["sources"]) == 2
    assert body["metrics"]["faithfulness"] == 1.0
    assert "retrieval_ms" in body["latency_ms"] and "generation_ms" in body["latency_ms"]


def test_chat_default_mode_is_async_and_returns_before_evaluation(client):
    """Locks in the deliberate default-mode change: evaluation (4-5 LLM
    judge calls) was the single most expensive stage on the critical path,
    so ChatRequest.mode now defaults to async rather than sync — the
    caller gets the answer immediately, with metrics/mcp_decision filled
    in later (background task + telemetry), not in this response. A
    caller that still wants the pre-emptive-gate contract passes
    mode="sync" explicitly, covered by the two tests above."""
    _wire([_chunk("c1"), _chunk("c2")])
    resp = client.post("/api/chat", json={"query": "what is X?", "collection_id": "col_1"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "async"
    assert body["blocked"] is False
    assert body["answer"] == "Grounded answer [1]."
    assert body["metrics"] is None
    assert body["mcp_decision"] is None


def test_chat_blocks_on_failing_metrics(client):
    """mode=sync explicitly: the MCP gate decision is what this test is
    checking, which only the immediate synchronous response reflects — see
    test_chat_happy_path_returns_grounded_answer_with_sources."""
    bad = EvaluationMetrics(
        context_precision=0.0, context_recall=0.0, faithfulness=0.0,
        answer_relevance=0.0, hit_rate=0.0, mrr=0.0, ndcg=0.0,
    )
    _wire([_chunk("c1")], metrics=bad)
    resp = client.post("/api/chat", json={"query": "what is X?", "collection_id": "col_1", "mode": "sync"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["blocked"] is True
    assert body["answer"] == GROUNDED_FALLBACK
    assert body["sources"] == []


def test_chat_refuses_up_front_when_no_chunks(client):
    # Empty retrieval trips the low-relevance guardrail before any generation
    # call is spent, and says so explicitly rather than improvising.
    _wire([], generation=GenerationService())
    resp = client.post("/api/chat", json={"query": "unknown?", "collection_id": "col_1"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["answer"] == NO_ANSWER_MESSAGE
    assert body["no_answer_reason"] == "low_retrieval_relevance"
    assert body["blocked"] is False
    assert body["sources"] == []


def test_chat_unknown_collection_returns_404(client):
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: type(
        "NoColl", (), {"get_collection": lambda self, cid: None}
    )()
    resp = client.post("/api/chat", json={"query": "x", "collection_id": "missing"})
    assert resp.status_code == 404
