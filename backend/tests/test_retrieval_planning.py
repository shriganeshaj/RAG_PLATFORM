"""Tests for RetrievalPlanner, MultiHopPlanner, and run_planned_retrieval."""
from __future__ import annotations

from types import SimpleNamespace

from app.models.schemas import RetrievalPlan, RetrievalRoutingStrategy, TaskType
from app.services.planning import retrieval_planner as planner_mod
from app.services.planning.retrieval_planner import MultiHopPlanner, RetrievalPlanner
from app.services.retrieval.planned_retrieval import run_planned_retrieval
from tests.conftest import make_chunk


def _settings(**overrides):
    base = dict(verification_temperature=0.0)
    base.update(overrides)
    return SimpleNamespace(**base)


# ─── RetrievalPlanner ────────────────────────────────────────────────────────

def test_plan_empty_query_returns_standard():
    plan = RetrievalPlanner(settings=_settings()).plan("")
    assert plan.retrieval_strategy == RetrievalRoutingStrategy.STANDARD


def test_plan_parses_dual_entity_json(monkeypatch):
    monkeypatch.setattr(
        planner_mod, "chat_completion",
        lambda messages, **kw: (
            '{"task_type": "comparison", "retrieval_strategy": "dual_entity", '
            '"requires_multi_hop": false, "requires_calculation": false, '
            '"requires_multimodal": false, "requires_document_summary": false, '
            '"comparison_entities": ["Product A", "Product B"], '
            '"calculation_operation": null, "calculation_required_values": []}'
        ),
    )
    plan = RetrievalPlanner(settings=_settings()).plan("Compare Product A and Product B")
    assert plan.task_type == TaskType.COMPARISON
    assert plan.retrieval_strategy == RetrievalRoutingStrategy.DUAL_ENTITY
    assert plan.comparison_entities == ["Product A", "Product B"]


def test_plan_dual_entity_with_fewer_than_two_entities_falls_back_to_standard(monkeypatch):
    monkeypatch.setattr(
        planner_mod, "chat_completion",
        lambda messages, **kw: (
            '{"task_type": "comparison", "retrieval_strategy": "dual_entity", '
            '"comparison_entities": ["Only One"]}'
        ),
    )
    plan = RetrievalPlanner(settings=_settings()).plan("q")
    assert plan.retrieval_strategy == RetrievalRoutingStrategy.STANDARD


def test_plan_invalid_strategy_falls_back_to_standard(monkeypatch):
    monkeypatch.setattr(
        planner_mod, "chat_completion",
        lambda messages, **kw: '{"task_type": "fact_lookup", "retrieval_strategy": "not_a_real_strategy"}',
    )
    plan = RetrievalPlanner(settings=_settings()).plan("q")
    assert plan.retrieval_strategy == RetrievalRoutingStrategy.STANDARD


def test_plan_on_llm_exception_falls_back_to_default_plan(monkeypatch):
    def boom(messages, **kw):
        raise RuntimeError("down")

    monkeypatch.setattr(planner_mod, "chat_completion", boom)
    plan = RetrievalPlanner(settings=_settings()).plan("q")
    assert plan == RetrievalPlan()


def test_plan_calculation_flag(monkeypatch):
    monkeypatch.setattr(
        planner_mod, "chat_completion",
        lambda messages, **kw: (
            '{"task_type": "calculation", "retrieval_strategy": "calculation", '
            '"requires_calculation": true, "calculation_operation": "percentage_change", '
            '"calculation_required_values": ["Q1 revenue", "Q2 revenue"]}'
        ),
    )
    plan = RetrievalPlanner(settings=_settings()).plan("What was the percentage increase?")
    assert plan.requires_calculation is True
    assert plan.calculation_operation == "percentage_change"
    assert plan.calculation_required_values == ["Q1 revenue", "Q2 revenue"]


# ─── MultiHopPlanner ─────────────────────────────────────────────────────────

def test_multi_hop_no_chunks_returns_empty():
    assert MultiHopPlanner(settings=_settings()).next_hop_query("q", []) == ""


def test_multi_hop_parses_second_hop_query(monkeypatch):
    monkeypatch.setattr(
        planner_mod, "chat_completion",
        lambda messages, **kw: '{"needs_second_hop": true, "second_hop_query": "Team X technology"}',
    )
    out = MultiHopPlanner(settings=_settings()).next_hop_query("q", [make_chunk("c1", 0.9)])
    assert out == "Team X technology"


def test_multi_hop_no_second_hop_needed(monkeypatch):
    monkeypatch.setattr(
        planner_mod, "chat_completion",
        lambda messages, **kw: '{"needs_second_hop": false, "second_hop_query": ""}',
    )
    out = MultiHopPlanner(settings=_settings()).next_hop_query("q", [make_chunk("c1", 0.9)])
    assert out == ""


def test_multi_hop_on_exception_returns_empty_not_raise(monkeypatch):
    def boom(messages, **kw):
        raise RuntimeError("down")

    monkeypatch.setattr(planner_mod, "chat_completion", boom)
    out = MultiHopPlanner(settings=_settings()).next_hop_query("q", [make_chunk("c1", 0.9)])
    assert out == ""


# ─── run_planned_retrieval() ─────────────────────────────────────────────────

class _FakeRetrieval:
    """retrieve_multimodal-capable fake — returns a fixed chunk set per
    query, tracked in .calls for assertions."""

    def __init__(self, chunks_by_query: dict):
        self._chunks_by_query = chunks_by_query
        self.calls: list[str] = []

    def retrieve_multimodal(self, query, collection_id, top_k, **kwargs):
        from app.services.retrieval.retrieval_service import RetrievalResult
        self.calls.append(query)
        chunks = self._chunks_by_query.get(query, [])
        return RetrievalResult(chunks=list(chunks))


def test_run_planned_retrieval_no_plan_falls_through_to_standard():
    chunks = [make_chunk("c1", 0.9)]
    retrieval = _FakeRetrieval({"q": chunks})
    planned = run_planned_retrieval(retrieval, retrieval_plan=None, query="q", collection_id="col_1", top_k=5)
    assert planned.result.chunks == chunks
    assert planned.hops == []
    assert retrieval.calls == ["q"]


def test_run_planned_retrieval_standard_strategy_passes_through():
    chunks = [make_chunk("c1", 0.9)]
    retrieval = _FakeRetrieval({"q": chunks})
    plan = RetrievalPlan(retrieval_strategy=RetrievalRoutingStrategy.STANDARD)
    planned = run_planned_retrieval(retrieval, retrieval_plan=plan, query="q", collection_id="col_1", top_k=5)
    assert planned.result.chunks == chunks
    assert planned.hops == []


class _KeywordRetrieval:
    """Returns the chunks registered for whichever keyword the query contains."""

    def __init__(self, by_keyword: dict):
        self._by_keyword = by_keyword
        self.calls: list[str] = []

    def retrieve_multimodal(self, query, collection_id, top_k, **kwargs):
        from app.services.retrieval.retrieval_service import RetrievalResult
        self.calls.append(query)
        for keyword, chunks in self._by_keyword.items():
            if keyword in query:
                return RetrievalResult(chunks=[c.model_copy(deep=True) for c in chunks])
        return RetrievalResult(chunks=[])


def test_run_planned_retrieval_dual_entity_retrieves_both_sides_and_merges():
    a_chunk = make_chunk("a1", 0.9)
    b_chunk = make_chunk("b1", 0.8)
    retrieval = _KeywordRetrieval({"Product A": [a_chunk], "Product B": [b_chunk]})
    plan = RetrievalPlan(
        retrieval_strategy=RetrievalRoutingStrategy.DUAL_ENTITY,
        comparison_entities=["Product A", "Product B"],
    )
    planned = run_planned_retrieval(
        retrieval, retrieval_plan=plan, query="compare Product A and Product B on price",
        collection_id="col_1", top_k=5,
    )
    assert {c.chunk_id for c in planned.result.chunks} == {"a1", "b1"}
    entity_hops = [h for h in planned.hops if h["kind"] == "entity"]
    assert [h["comparison_entity"] for h in entity_hops] == ["Product A", "Product B"]
    # Each sub-query is about ITS subject only: the old splitter appended the whole
    # question, so subject A's search still named subject B and pulled B's chunks in.
    a_query = next(h["query_used"] for h in entity_hops if h["comparison_entity"] == "Product A")
    b_query = next(h["query_used"] for h in entity_hops if h["comparison_entity"] == "Product B")
    assert "Product B" not in a_query and "Product A" not in b_query
    assert "price" in a_query and "price" in b_query
    # ...and every chunk records which sub-query it answers.
    by_id = {c.chunk_id: c for c in planned.result.chunks}
    assert by_id["a1"].subqueries == [0] and by_id["b1"].subqueries == [1]


def test_run_planned_retrieval_dual_entity_deduplicates_shared_chunks():
    shared = make_chunk("shared1", 0.9)
    retrieval = _FakeRetrieval({
        "A q": [shared],
        "B q": [shared],
    })
    plan = RetrievalPlan(retrieval_strategy=RetrievalRoutingStrategy.DUAL_ENTITY, comparison_entities=["A", "B"])
    planned = run_planned_retrieval(retrieval, retrieval_plan=plan, query="q", collection_id="col_1", top_k=5)
    assert len(planned.result.chunks) == 1


def test_run_planned_retrieval_multi_hop_adds_second_hop_when_needed():
    hop1_chunk = make_chunk("h1", 0.9)
    hop2_chunk = make_chunk("h2", 0.7)
    retrieval = _FakeRetrieval({
        "original question": [hop1_chunk],
        "second hop query": [hop2_chunk],
    })
    plan = RetrievalPlan(retrieval_strategy=RetrievalRoutingStrategy.MULTI_HOP, requires_multi_hop=True)

    class _FakeMultiHopPlanner:
        def next_hop_query(self, query, chunks):
            return "second hop query"

    planned = run_planned_retrieval(
        retrieval, retrieval_plan=plan, multi_hop_planner=_FakeMultiHopPlanner(),
        query="original question", collection_id="col_1", top_k=5,
    )
    chunk_ids = {c.chunk_id for c in planned.result.chunks}
    assert chunk_ids == {"h1", "h2"}
    assert len(planned.hops) == 2  # never exceeds MAX_RETRIEVAL_HOPS
    assert planned.hops[0]["hop_number"] == 1
    assert planned.hops[1]["hop_number"] == 2


def test_run_planned_retrieval_multi_hop_stops_at_one_hop_when_sufficient():
    hop1_chunk = make_chunk("h1", 0.9)
    retrieval = _FakeRetrieval({"q": [hop1_chunk]})
    plan = RetrievalPlan(retrieval_strategy=RetrievalRoutingStrategy.MULTI_HOP)

    class _FakeMultiHopPlanner:
        def next_hop_query(self, query, chunks):
            return ""  # hop 1 already sufficient

    planned = run_planned_retrieval(
        retrieval, retrieval_plan=plan, multi_hop_planner=_FakeMultiHopPlanner(),
        query="q", collection_id="col_1", top_k=5,
    )
    assert len(planned.hops) == 1
    assert retrieval.calls == ["q"]  # never made a second retrieval call


def test_run_planned_retrieval_multi_hop_never_exceeds_two_calls_even_with_a_misbehaving_planner():
    """MAX_RETRIEVAL_HOPS enforcement: run_planned_retrieval calls the
    multi-hop planner at most ONCE per request by construction (no loop),
    so even a planner that would ask for endless hops cannot cause more
    than 2 total retrieval calls."""
    retrieval = _FakeRetrieval({"q": [make_chunk("h1", 0.9)], "next": [make_chunk("h2", 0.8)]})
    plan = RetrievalPlan(retrieval_strategy=RetrievalRoutingStrategy.MULTI_HOP)

    class _GreedyMultiHopPlanner:
        def next_hop_query(self, query, chunks):
            return "next"  # would ask for more if given the chance

    run_planned_retrieval(
        retrieval, retrieval_plan=plan, multi_hop_planner=_GreedyMultiHopPlanner(),
        query="q", collection_id="col_1", top_k=5,
    )
    assert len(retrieval.calls) == 2


# ─── Authorization on every hop ──────────────────────────────────────────────

class _AccessRecordingRetrieval:
    """Records the access object every individual retrieval call was made with."""

    def __init__(self, by_keyword: dict):
        self._by_keyword = by_keyword
        self.accesses: list = []
        self.queries: list[str] = []

    def retrieve_multimodal(self, query, collection_id, top_k, **kwargs):
        from app.services.retrieval.retrieval_service import RetrievalResult
        self.queries.append(query)
        self.accesses.append(kwargs.get("access"))
        for keyword, chunks in self._by_keyword.items():
            if keyword in query:
                return RetrievalResult(chunks=[c.model_copy(deep=True) for c in chunks])
        return RetrievalResult(chunks=[])


def _caller_access(allowed):
    from types import SimpleNamespace
    return SimpleNamespace(tenant_id="tenant-a", user_id="u1", allowed_document_ids=frozenset(allowed))


def _assert_no_hop_widens(retrieval, allowed):
    assert retrieval.accesses, "no retrieval call was made"
    for access in retrieval.accesses:
        # a hop must carry the caller's access (or a narrowing of it), never nothing and never more
        assert access is not None
        assert getattr(access, "tenant_id", None) == "tenant-a"
        assert set(access.allowed_document_ids) <= set(allowed)


def test_every_decomposed_hop_carries_the_callers_authorization():
    retrieval = _AccessRecordingRetrieval({"Product A": [make_chunk("a1", 0.9)], "Product B": [make_chunk("b1", 0.8)]})
    plan = RetrievalPlan(
        retrieval_strategy=RetrievalRoutingStrategy.DUAL_ENTITY, comparison_entities=["Product A", "Product B"],
    )
    run_planned_retrieval(
        retrieval, retrieval_plan=plan, query="compare Product A and Product B on price",
        collection_id="col_1", top_k=5, access=_caller_access({"doc_1", "doc_2"}),
    )
    assert len(retrieval.accesses) >= 2
    _assert_no_hop_widens(retrieval, {"doc_1", "doc_2"})


def test_second_hop_carries_the_callers_authorization():
    retrieval = _AccessRecordingRetrieval({"original question": [make_chunk("h1", 0.9)], "second hop query": [make_chunk("h2", 0.7)]})
    plan = RetrievalPlan(retrieval_strategy=RetrievalRoutingStrategy.MULTI_HOP, requires_multi_hop=True)

    class _Planner:
        def next_hop_query(self, query, chunks):
            return "second hop query"

    run_planned_retrieval(
        retrieval, retrieval_plan=plan, multi_hop_planner=_Planner(), query="original question",
        collection_id="col_1", top_k=5, access=_caller_access({"doc_1"}),
    )
    assert "second hop query" in retrieval.queries
    _assert_no_hop_widens(retrieval, {"doc_1"})
