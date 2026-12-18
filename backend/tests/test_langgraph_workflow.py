"""
Tests for the LangGraph self-correcting workflow backend (WORKFLOW_BACKEND=
langgraph). Fully offline, synchronous — no real LLM/embedding/network calls,
mirroring conftest.py's stated principles. Node-level fakes are injected the
same way LLMQueryRewriter/LLMReranker accept injectable functions elsewhere
in this codebase; MCPService itself is used directly (no network calls, so
no fake needed) to drive real gate behavior off the fake evaluation metrics.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api import deps
from app.core.config import Settings
from app.main import app
from app.models.schemas import (
    ChatRequest,
    EvaluationMetrics,
    ExecutionMode,
    MCPThresholds,
    RetrievalStrategy,
    SourceAttribution,
)
from app.services.generation.generation_service import GROUNDED_FALLBACK
from app.services.mcp.mcp_service import FALLBACK_MESSAGE, MCPService
from app.services.workflow.graph import WorkflowServices, build_workflow_graph
from app.services.workflow.nodes import escalate_params, plan_node_factory
from app.services.workflow.workflow_service import WorkflowService
from tests.conftest import make_chunk


# -- Shared helpers / fakes --------------------------------------------------

def _fake_settings(**overrides):
    base = dict(
        top_k=5,
        retrieval_strategy=RetrievalStrategy.DENSE.value,
        spell_correction_enabled=False,
        query_rewriting_enabled=False,
        reranking_enabled=False,
        rerank_input_k=20,
        retrieval_candidate_k=20,
        llm_fallback_message_enabled=False,
        embedding_version="test-model@1024",
        max_retry_loops=1,
        workflow_backend="langgraph",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _metrics(faithfulness: float, **overrides) -> EvaluationMetrics:
    base = dict(
        context_precision=1.0, context_recall=1.0, faithfulness=faithfulness,
        answer_relevance=1.0, hit_rate=1.0, mrr=1.0, ndcg=1.0,
    )
    base.update(overrides)
    return EvaluationMetrics(**base)


def _request(**overrides) -> ChatRequest:
    base = dict(query="what is X?", collection_id="col_1")
    base.update(overrides)
    return ChatRequest(**base)


class FakeObservability:
    def __init__(self):
        self.spans_started: list[str] = []
        self.spans_data: dict[str, dict] = {}
        self.finalized: dict | None = None

    def start_trace(self, **kw):
        pass

    def start_span(self, trace_id, name):
        self.spans_started.append(name)

    def end_span(self, trace_id, name, data):
        self.spans_data[name] = data

    def set_metrics(self, trace_id, metrics):
        pass

    def set_mcp_decision(self, trace_id, decision):
        pass

    def finalize_trace(self, trace_id, answer, blocked, retry_count=0):
        self.finalized = {"answer": answer, "blocked": blocked, "retry_count": retry_count}


class FakeSpellCorrector:
    def correct(self, query, known_word=None):
        return query


class FakeRewriter:
    def rewrite(self, query):
        return query


class FakeRetrieval:
    def __init__(self, chunks):
        self._chunks = chunks
        self.calls: list[dict] = []

    def retrieve(self, query, collection_id, top_k, document_id=None, strategy=None):
        self.calls.append({"query": query, "top_k": top_k, "strategy": strategy})
        return list(self._chunks)


class FakeReranker:
    def rerank(self, query, chunks, top_k=None):
        return chunks if top_k is None else chunks[:top_k]


class FakeGeneration:
    def __init__(self):
        self.calls = 0

    def generate(self, query, chunks, **kwargs):
        self.calls += 1
        sources = [
            SourceAttribution(document_id=c.document_id, page_number=c.page_number,
                               chunk_id=c.chunk_id, snippet=c.text[:50])
            for c in chunks
        ]
        return f"Grounded answer (attempt {self.calls}).", sources, "PROMPT"

    def generate_fallback(self, query):
        return "LLM low-confidence message."


class FakeEvaluationSequence:
    """Returns metrics from a fixed sequence, one per call; the last entry
    repeats once the sequence is exhausted."""

    def __init__(self, metrics_sequence):
        self._seq = list(metrics_sequence)
        self.calls = 0

    def evaluate(self, query, chunks, answer, ground_truth=None, evidence=None):
        self.calls += 1
        idx = min(self.calls - 1, len(self._seq) - 1)
        return self._seq[idx]


def _build_graph(evaluation, settings, chunks=None, generation=None):
    services = WorkflowServices(
        spell_corrector=FakeSpellCorrector(),
        rewriter=FakeRewriter(),
        retrieval=FakeRetrieval(chunks or [make_chunk("c1", 0.9)]),
        reranker=FakeReranker(),
        generation=generation or FakeGeneration(),
        evaluation=evaluation,
        mcp=MCPService(MCPThresholds(context_precision_min=0.0, faithfulness_min=0.5)),
        observability=FakeObservability(),
        settings=settings,
    )
    return build_workflow_graph(services), services


# -- Pure escalate_params tests ----------------------------------------------

def test_escalate_params_first_lever_enables_rewrite():
    top_k, strategy, rewrite, rerank = escalate_params(
        top_k=5, strategy=RetrievalStrategy.DENSE, rewrite_enabled=False,
        rerank_enabled=False, reason="low_faithfulness",
    )
    assert (rewrite, strategy, rerank) == (True, RetrievalStrategy.DENSE, False)


def test_escalate_params_second_lever_switches_to_hybrid_rrf():
    top_k, strategy, rewrite, rerank = escalate_params(
        top_k=5, strategy=RetrievalStrategy.DENSE, rewrite_enabled=True,
        rerank_enabled=False, reason="low_faithfulness",
    )
    assert (rewrite, strategy, rerank) == (True, RetrievalStrategy.HYBRID_RRF, False)


def test_escalate_params_third_lever_enables_rerank():
    top_k, strategy, rewrite, rerank = escalate_params(
        top_k=5, strategy=RetrievalStrategy.HYBRID_RRF, rewrite_enabled=True,
        rerank_enabled=False, reason="low_faithfulness",
    )
    assert (rewrite, strategy, rerank) == (True, RetrievalStrategy.HYBRID_RRF, True)


def test_escalate_params_all_levers_exhausted_returns_unchanged():
    result = escalate_params(
        top_k=5, strategy=RetrievalStrategy.HYBRID_RRF, rewrite_enabled=True,
        rerank_enabled=True, reason="low_faithfulness",
    )
    assert result == (5, RetrievalStrategy.HYBRID_RRF, True, True)


# -- plan_node first-pass parity ---------------------------------------------

def test_plan_node_first_pass_matches_chat_py_formula():
    settings = _fake_settings(
        top_k=5, retrieval_strategy=RetrievalStrategy.HYBRID_RRF.value,
        query_rewriting_enabled=False, reranking_enabled=True, rerank_input_k=20,
    )
    state = {
        "retry_count": 0, "query": "what is X?",
        "request_top_k": None, "request_strategy": None, "request_spell_correct": None,
        "request_rewrite": None, "request_rerank": None,
    }
    out = plan_node_factory(settings)(state)
    assert out["top_k"] == 5
    assert out["strategy"] == RetrievalStrategy.HYBRID_RRF
    assert out["rewrite_enabled"] is False
    assert out["rerank_enabled"] is True
    # rerank on => retrieve_k over-fetches to rerank_input_k, same as chat.py:72
    assert out["retrieve_k"] == max(5, 20)
    assert out["search_query"] == "what is X?"


def test_plan_node_first_pass_honors_request_overrides():
    settings = _fake_settings()
    state = {
        "retry_count": 0, "query": "q",
        "request_top_k": 8, "request_strategy": RetrievalStrategy.SPARSE, "request_spell_correct": None,
        "request_rewrite": True, "request_rerank": False,
    }
    out = plan_node_factory(settings)(state)
    assert out["top_k"] == 8
    assert out["strategy"] == RetrievalStrategy.SPARSE
    assert out["rewrite_enabled"] is True
    assert out["rerank_enabled"] is False
    assert out["retrieve_k"] == 8  # no rerank => no over-fetch


# -- Graph-level tests --------------------------------------------------------

def test_workflow_allows_on_first_pass_without_retry():
    evaluation = FakeEvaluationSequence([_metrics(1.0)])
    settings = _fake_settings()
    graph, services = _build_graph(evaluation, settings)

    initial_state = {
        "trace_id": "t1", "query": "what is X?", "collection_id": "col_1",
        "document_id": None, "ground_truth": None, "mode": ExecutionMode.SYNC,
        "request_top_k": None, "request_strategy": None, "request_spell_correct": None,
        "request_rewrite": None, "request_rerank": None,
        "max_retry_loops": settings.max_retry_loops, "retry_count": 0, "latency": {},
    }
    final_state = graph.invoke(initial_state, config={"recursion_limit": 50})

    assert final_state["blocked"] is False
    assert final_state["retry_count"] == 0
    assert evaluation.calls == 1
    assert services.retrieval.calls[0]["strategy"] == RetrievalStrategy.DENSE
    # Guardrail spans (guardrail_output, ...) are recorded alongside the pipeline stages; this asserts the stages.
    assert [n for n in services.observability.spans_started if not n.startswith("guardrail_")] == ["retrieval", "generation", "evaluation", "gate"]
    assert services.observability.finalized == {
        "answer": final_state["answer"], "blocked": False, "retry_count": 0,
    }


def test_workflow_retries_then_allows():
    # First pass: faithfulness fails the 0.5 gate -> retry. Second: passes.
    evaluation = FakeEvaluationSequence([_metrics(0.0), _metrics(1.0)])
    settings = _fake_settings(query_rewriting_enabled=False)
    graph, services = _build_graph(evaluation, settings)

    initial_state = {
        "trace_id": "t2", "query": "what is X?", "collection_id": "col_1",
        "document_id": None, "ground_truth": None, "mode": ExecutionMode.SYNC,
        "request_top_k": None, "request_strategy": None, "request_spell_correct": None,
        "request_rewrite": None, "request_rerank": None,
        "max_retry_loops": settings.max_retry_loops, "retry_count": 0, "latency": {},
    }
    final_state = graph.invoke(initial_state, config={"recursion_limit": 50})

    assert final_state["blocked"] is False
    assert final_state["retry_count"] == 1
    assert evaluation.calls == 2
    assert len(services.retrieval.calls) == 2

    # Retry-pass spans get a distinct suffix, not a name collision with pass 1.
    assert "retrieval" in services.observability.spans_started
    assert "retrieval_attempt_2" in services.observability.spans_started
    assert "generation_attempt_2" in services.observability.spans_started
    assert "evaluation_attempt_2" in services.observability.spans_started
    assert "gate_attempt_2" in services.observability.spans_started
    # rewrite was off on attempt 1 (skipped) and escalated on for attempt 2.
    assert "rewrite" not in services.observability.spans_started
    assert "rewrite_attempt_2" in services.observability.spans_started

    # The escalated param actually reached the second retrieval call's span.
    assert services.observability.spans_data["retrieval"]["rewrite_enabled"] is False
    assert services.observability.spans_data["retrieval_attempt_2"]["rewrite_enabled"] is True


@pytest.mark.parametrize("llm_fallback_enabled", [False, True])
def test_workflow_exhausts_retries_and_falls_back(llm_fallback_enabled):
    evaluation = FakeEvaluationSequence([_metrics(0.0)])  # always fails
    settings = _fake_settings(max_retry_loops=1, llm_fallback_message_enabled=llm_fallback_enabled)
    graph, services = _build_graph(evaluation, settings)

    initial_state = {
        "trace_id": "t3", "query": "what is X?", "collection_id": "col_1",
        "document_id": None, "ground_truth": None, "mode": ExecutionMode.SYNC,
        "request_top_k": None, "request_strategy": None, "request_spell_correct": None,
        "request_rewrite": None, "request_rerank": None,
        "max_retry_loops": settings.max_retry_loops, "retry_count": 0, "latency": {},
    }
    final_state = graph.invoke(initial_state, config={"recursion_limit": 50})

    # max_retry_loops=1 => exactly 2 total attempts (initial + 1 retry).
    assert evaluation.calls == 2
    assert final_state["blocked"] is True
    assert final_state["final_sources"] == []
    if llm_fallback_enabled:
        assert final_state["final_answer"] == "LLM low-confidence message."
    else:
        assert final_state["final_answer"] == FALLBACK_MESSAGE


class _ChangingRetrieval:
    """Returns different evidence on every call, so a retry really is a new attempt."""

    def __init__(self):
        self.calls = 0

    def retrieve(self, query, collection_id, top_k, **kwargs):
        self.calls += 1
        return [make_chunk(f"c{self.calls}", 0.9)]


def _workflow(evaluation, retrieval, settings):
    return WorkflowService(
        spell_corrector=FakeSpellCorrector(), rewriter=FakeRewriter(), retrieval=retrieval,
        reranker=FakeReranker(), generation=FakeGeneration(), evaluation=evaluation,
        mcp=MCPService(MCPThresholds(context_precision_min=0.0, faithfulness_min=0.5)),
        observability=FakeObservability(), settings=settings,
    )


def test_workflow_recursion_limit_sized_for_larger_max_retry_loops():
    evaluation = FakeEvaluationSequence([_metrics(0.0)])  # always fails
    workflow = _workflow(evaluation, _ChangingRetrieval(), _fake_settings(max_retry_loops=5))
    final_state = workflow.run(_request(), "t4")  # must not raise GraphRecursionError
    assert final_state["blocked"] is True
    assert evaluation.calls == 6  # max_retry_loops + 1: every retry saw new evidence


def test_a_retry_that_retrieves_the_same_evidence_is_not_repeated():
    """The first attempt was blocked; the retry was shown exactly the same chunks.
    Another pass would ask the same question of the same evidence, so the graph
    falls back instead of spending the remaining retry budget on a repeat."""
    evaluation = FakeEvaluationSequence([_metrics(0.0)])  # always fails
    retrieval = FakeRetrieval([make_chunk("c1", 0.9)])      # identical every pass
    workflow = _workflow(evaluation, retrieval, _fake_settings(max_retry_loops=5))
    final_state = workflow.run(_request(), "t5")
    assert final_state["blocked"] is True and final_state["retrieval_exhausted"] is True
    assert evaluation.calls == 2, "attempt 1, then ONE retry that proved retrieval has nothing new"


def test_a_first_blocked_attempt_is_always_retried_once():
    evaluation = FakeEvaluationSequence([_metrics(0.0)])
    workflow = _workflow(evaluation, FakeRetrieval([make_chunk("c1", 0.9)]), _fake_settings(max_retry_loops=1))
    workflow.run(_request(), "t6")
    assert evaluation.calls == 2


# -- Config validation --------------------------------------------------------

def test_workflow_backend_valid_values_accepted():
    assert Settings(workflow_backend="langgraph").workflow_backend == "langgraph"
    assert Settings(workflow_backend="linear").workflow_backend == "linear"


def test_workflow_backend_invalid_value_rejected():
    with pytest.raises(ValidationError) as exc:
        Settings(workflow_backend="bogus")
    assert "WORKFLOW_BACKEND" in str(exc.value)


def test_max_retry_loops_default_is_one():
    assert Settings().max_retry_loops == 1


# -- Endpoint-level tests -----------------------------------------------------

class _FakeStore:
    def get_collection(self, collection_id):
        return {"id": collection_id}


@pytest.fixture
def client():
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_chat_endpoint_langgraph_backend_allow(monkeypatch):
    settings = _fake_settings(workflow_backend="langgraph")
    monkeypatch.setattr("app.api.chat.get_settings", lambda: settings)

    evaluation = FakeEvaluationSequence([_metrics(1.0)])
    workflow = WorkflowService(
        spell_corrector=FakeSpellCorrector(), rewriter=FakeRewriter(), retrieval=FakeRetrieval([make_chunk("c1", 0.9)]),
        reranker=FakeReranker(), generation=FakeGeneration(), evaluation=evaluation,
        mcp=MCPService(MCPThresholds(context_precision_min=0.0, faithfulness_min=0.5)),
        observability=FakeObservability(), settings=settings,
    )
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: _FakeStore()
    app.dependency_overrides[deps.get_workflow_service_dep] = lambda: workflow

    client = TestClient(app)
    # mode=sync explicitly: ChatRequest now defaults to async, but this test
    # checks the immediate response body, which only sync guarantees reflects
    # the finished graph run.
    resp = client.post("/api/chat", json={"query": "what is X?", "collection_id": "col_1", "mode": "sync"})
    app.dependency_overrides.clear()

    assert resp.status_code == 200
    body = resp.json()
    assert body["blocked"] is False
    assert body["latency_ms"]["retry_count"] == 0.0


def test_chat_endpoint_langgraph_backend_blocks_then_falls_back(monkeypatch):
    settings = _fake_settings(workflow_backend="langgraph", max_retry_loops=0)
    monkeypatch.setattr("app.api.chat.get_settings", lambda: settings)

    evaluation = FakeEvaluationSequence([_metrics(0.0)])  # always fails
    workflow = WorkflowService(
        spell_corrector=FakeSpellCorrector(), rewriter=FakeRewriter(), retrieval=FakeRetrieval([make_chunk("c1", 0.9)]),
        reranker=FakeReranker(), generation=FakeGeneration(), evaluation=evaluation,
        mcp=MCPService(MCPThresholds(context_precision_min=0.0, faithfulness_min=0.5)),
        observability=FakeObservability(), settings=settings,
    )
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: _FakeStore()
    app.dependency_overrides[deps.get_workflow_service_dep] = lambda: workflow

    client = TestClient(app)
    # mode=sync explicitly: this test checks the MCP block reflected in the
    # immediate response, which only sync guarantees (see the allow-path
    # test above for the same reasoning).
    resp = client.post("/api/chat", json={"query": "what is X?", "collection_id": "col_1", "mode": "sync"})
    app.dependency_overrides.clear()

    assert resp.status_code == 200
    body = resp.json()
    assert body["blocked"] is True
    assert body["sources"] == []
    assert body["answer"] == FALLBACK_MESSAGE
    assert evaluation.calls == 1  # max_retry_loops=0 => no retry, immediate fallback


def test_chat_endpoint_default_backend_is_linear_and_untouched(client):
    # No settings override at all: the real get_settings() singleton is used,
    # whose default workflow_backend is "linear" — the langgraph branch in
    # chat.py must never be taken, and behavior matches test_e2e.py exactly.
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: _FakeStore()
    app.dependency_overrides[deps.get_query_rewriter_service] = lambda: FakeRewriter()
    app.dependency_overrides[deps.get_retrieval_service] = lambda: FakeRetrieval([make_chunk("c1", 0.9)])
    app.dependency_overrides[deps.get_reranker_service] = lambda: FakeReranker()
    app.dependency_overrides[deps.get_generation_service] = lambda: FakeGeneration()
    app.dependency_overrides[deps.get_evaluation_service] = lambda: FakeEvaluationSequence([_metrics(1.0)])

    resp = client.post("/api/chat", json={"query": "what is X?", "collection_id": "col_1"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["blocked"] is False
    assert "retry_count" not in body["latency_ms"]  # linear path never stamps this
