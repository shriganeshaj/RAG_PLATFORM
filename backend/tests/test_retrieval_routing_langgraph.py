"""
Tests for retrieval routing wired into the LangGraph workflow
(plan_retrieval node, gated by retrieval_routing_enabled). Mirrors
test_grounded_langgraph.py's fake/fixture style.
"""
from __future__ import annotations

from types import SimpleNamespace

from app.models.schemas import (
    EvaluationMetrics,
    ExecutionMode,
    RetrievalPlan,
    RetrievalRoutingStrategy,
    RetrievalStrategy,
    SourceAttribution,
)
from app.services.mcp.mcp_service import MCPService, MCPThresholds
from app.services.workflow.graph import WorkflowServices, build_workflow_graph
from tests.conftest import make_chunk


def _fake_settings(**overrides):
    base = dict(
        top_k=5, retrieval_strategy=RetrievalStrategy.DENSE.value,
        spell_correction_enabled=False, query_rewriting_enabled=False,
        reranking_enabled=False, rerank_input_k=20, retrieval_candidate_k=20,
        llm_fallback_message_enabled=False, embedding_version="test-model@1024",
        max_retry_loops=1, workflow_backend="langgraph",
        claim_verification_enabled=False, retrieval_routing_enabled=True,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


class FakeObservability:
    def __init__(self):
        self.spans_started: list[str] = []
        self.spans_data: dict[str, dict] = {}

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
        pass


class FakePassthrough:
    def correct(self, query, known_word=None):
        return query

    def rewrite(self, query):
        return query


class FakeReranker:
    def rerank(self, query, chunks, top_k=None):
        return chunks if top_k is None else chunks[:top_k]


class FakeGeneration:
    def generate(self, query, chunks, **kwargs):
        sources = [
            SourceAttribution(document_id=c.document_id, page_number=c.page_number, chunk_id=c.chunk_id, snippet=c.text[:50])
            for c in chunks
        ]
        return "answer", sources, "PROMPT"

    def generate_fallback(self, query):
        return "fallback"


class FakeEvaluation:
    def evaluate(self, query, chunks, answer, ground_truth=None, evidence=None):
        return EvaluationMetrics(
            context_precision=1.0, context_recall=1.0, faithfulness=1.0,
            answer_relevance=1.0, hit_rate=1.0, mrr=1.0, ndcg=1.0,
        )


class FakeRetrievalPlanner:
    def __init__(self, plan):
        self._plan = plan
        self.calls = 0

    def plan(self, query):
        self.calls += 1
        return self._plan


class FakeMultimodalRetrieval:
    """retrieve_multimodal-capable fake, tracked by query for assertions."""

    def __init__(self, chunks_by_query: dict):
        self._chunks_by_query = chunks_by_query
        self.calls: list[str] = []

    def retrieve_multimodal(self, query, collection_id, top_k, **kwargs):
        from app.services.retrieval.retrieval_service import RetrievalResult
        self.calls.append(query)
        return RetrievalResult(chunks=list(self._chunks_by_query.get(query, [])))


class KeywordMultimodalRetrieval(FakeMultimodalRetrieval):
    """Chunks for A when the query starts with the single-letter subject "A",
    for B when it starts with "B"; nothing for the full question."""

    def retrieve_multimodal(self, query, collection_id, top_k, **kwargs):
        from app.services.retrieval.retrieval_service import RetrievalResult
        self.calls.append(query)
        words = query.split()
        key = {"A": "__A__", "B": "__B__"}.get(words[0] if words else "")
        return RetrievalResult(chunks=list(self._chunks_by_query.get(key, [])))


def _initial_state(settings):
    return {
        "trace_id": "t1", "query": "compare A and B", "collection_id": "col_1",
        "document_id": None, "ground_truth": None, "mode": ExecutionMode.SYNC,
        "request_top_k": None, "request_strategy": None, "request_spell_correct": None,
        "request_rewrite": None, "request_rerank": None,
        "max_retry_loops": settings.max_retry_loops, "max_repair_attempts": 0,
        "retry_count": 0, "repair_count": 0, "latency": {}, "retrieval_hops": [],
    }


def test_retrieval_routing_disabled_skips_plan_retrieval_node():
    settings = _fake_settings(retrieval_routing_enabled=False)
    a_chunk = make_chunk("a1", 0.9)
    retrieval = FakeMultimodalRetrieval({"compare A and B": [a_chunk]})
    planner = FakeRetrievalPlanner(RetrievalPlan())
    services = WorkflowServices(
        spell_corrector=FakePassthrough(), rewriter=FakePassthrough(), retrieval=retrieval,
        reranker=FakeReranker(), generation=FakeGeneration(), evaluation=FakeEvaluation(),
        mcp=MCPService(MCPThresholds(context_precision_min=0.0, faithfulness_min=0.5)),
        observability=FakeObservability(), settings=settings, retrieval_planner=planner,
    )
    graph = build_workflow_graph(services)
    graph.invoke(_initial_state(settings), config={"recursion_limit": 50})

    assert "retrieval_planning" not in services.observability.spans_started
    assert planner.calls == 0
    assert retrieval.calls == ["compare A and B"]


def test_retrieval_routing_enabled_uses_deterministic_plan_for_an_extractable_comparison():
    """Parity with the linear pipeline: when the free classifier can name the
    comparison subjects, the LLM planner is not called (it is a full generation
    round trip) and the graph retrieves each side."""
    settings = _fake_settings(retrieval_routing_enabled=True, query_classification_enabled=True)
    a_chunk = make_chunk("a1", 0.9)
    b_chunk = make_chunk("b1", 0.8)
    retrieval = KeywordMultimodalRetrieval({"__A__": [a_chunk], "__B__": [b_chunk]})
    planner = FakeRetrievalPlanner(RetrievalPlan())
    services = WorkflowServices(
        spell_corrector=FakePassthrough(), rewriter=FakePassthrough(), retrieval=retrieval,
        reranker=FakeReranker(), generation=FakeGeneration(), evaluation=FakeEvaluation(),
        mcp=MCPService(MCPThresholds(context_precision_min=0.0, faithfulness_min=0.5)),
        observability=FakeObservability(), settings=settings, retrieval_planner=planner,
    )
    final_state = build_workflow_graph(services).invoke(
        _initial_state(settings), config={"recursion_limit": 50},
    )

    assert "retrieval_planning" in services.observability.spans_started
    assert planner.calls == 0
    assert {c.chunk_id for c in final_state["chunks"]} == {"a1", "b1"}
    # The question itself plus one targeted search per subject.
    assert len(final_state["retrieval_hops"]) == 3
    assert sorted(retrieval.calls) == sorted(["compare A and B", "A", "B"])


def test_retrieval_routing_enabled_calls_the_llm_planner_when_the_classifier_cannot_decide():
    settings = _fake_settings(retrieval_routing_enabled=True, query_classification_enabled=True)
    a_chunk = make_chunk("a1", 0.9)
    b_chunk = make_chunk("b1", 0.8)
    retrieval = KeywordMultimodalRetrieval({"__A__": [a_chunk], "__B__": [b_chunk]})
    plan = RetrievalPlan(retrieval_strategy=RetrievalRoutingStrategy.DUAL_ENTITY, comparison_entities=["A", "B"])
    planner = FakeRetrievalPlanner(plan)
    services = WorkflowServices(
        spell_corrector=FakePassthrough(), rewriter=FakePassthrough(), retrieval=retrieval,
        reranker=FakeReranker(), generation=FakeGeneration(), evaluation=FakeEvaluation(),
        mcp=MCPService(MCPThresholds(context_precision_min=0.0, faithfulness_min=0.5)),
        observability=FakeObservability(), settings=settings, retrieval_planner=planner,
    )
    state = _initial_state(settings)
    state["query"] = "Explain how the scheduler assigns jobs when a queue backs up"
    final_state = build_workflow_graph(services).invoke(state, config={"recursion_limit": 50})

    assert planner.calls == 1
    assert {c.chunk_id for c in final_state["chunks"]} >= {"a1", "b1"}
