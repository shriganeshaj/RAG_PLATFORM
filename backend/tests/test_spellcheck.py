"""Tests for the spell-correction stage: SpellCorrector itself, and its
wiring into both the linear chat.py pipeline and the LangGraph workflow."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.core.config import Settings
from app.main import app
from app.models.schemas import (
    ChatRequest, EvaluationMetrics, ExecutionMode, MCPThresholds, RetrievalStrategy, SourceAttribution,
)
from app.services.mcp.mcp_service import MCPService
from app.services.query_rewriting.spellcheck_service import SpellCorrector
from app.services.workflow.graph import WorkflowServices, build_workflow_graph
from tests.conftest import make_chunk


# -- Core correct() behavior (mirrors test_query_rewriter.py) ---------------

def test_correct_returns_corrected_value():
    sc = SpellCorrector(correct_fn=lambda q: "what is the refund policy")
    assert sc.correct("waht is the refund policy") == "what is the refund policy"


def test_correct_empty_input_returns_input():
    sc = SpellCorrector(correct_fn=lambda q: "should not be called")
    assert sc.correct("   ") == "   "


def test_correct_blank_result_falls_back_to_original():
    sc = SpellCorrector(correct_fn=lambda q: "   ")
    assert sc.correct("original") == "original"


def test_correct_exception_falls_back_to_original():
    def boom(q):
        raise RuntimeError("LLM down")

    sc = SpellCorrector(correct_fn=boom)
    assert sc.correct("original") == "original"


# -- LLM parsing (chat_completion mocked) -----------------------------------

def test_llm_correct_parses_json(monkeypatch):
    sc = SpellCorrector()
    monkeypatch.setattr(
        "app.services.query_rewriting.spellcheck_service.chat_completion",
        lambda **kw: 'sure: {"corrected_query": "what is pyspark"} ok',
    )
    assert sc._llm_correct("waht is pyspark") == "what is pyspark"


def test_llm_correct_raises_without_json(monkeypatch):
    sc = SpellCorrector()
    monkeypatch.setattr(
        "app.services.query_rewriting.spellcheck_service.chat_completion",
        lambda **kw: "no json",
    )
    with pytest.raises(ValueError):
        sc._llm_correct("q")


def test_llm_correct_raises_without_field(monkeypatch):
    sc = SpellCorrector()
    monkeypatch.setattr(
        "app.services.query_rewriting.spellcheck_service.chat_completion",
        lambda **kw: '{"something_else": 1}',
    )
    with pytest.raises(ValueError):
        sc._llm_correct("q")


# -- Config -------------------------------------------------------------

def test_spell_correction_enabled_by_default():
    assert Settings().spell_correction_enabled is True


# -- Linear pipeline: spellcheck chains into rewrite -------------------------

class _FakeStore:
    def get_collection(self, cid):
        return {"id": cid}


class _FakeObservability:
    def start_trace(self, **kw): pass
    def start_span(self, *a, **kw): pass
    def end_span(self, *a, **kw): pass
    def set_metrics(self, *a, **kw): pass
    def set_mcp_decision(self, *a, **kw): pass
    def finalize_trace(self, *a, **kw): pass


class _FakeRetrieval:
    def __init__(self):
        self.queries = []

    def retrieve(self, query, collection_id, top_k, document_id=None, strategy=None):
        self.queries.append(query)
        return [make_chunk("c1", 0.9)]


class _FakeReranker:
    def rerank(self, query, chunks, top_k=None):
        return chunks if top_k is None else chunks[:top_k]


class _FakeGeneration:
    def generate(self, query, chunks, **kwargs):
        return "answer", [], "PROMPT"


class _FakeEvaluation:
    def evaluate(self, query, chunks, answer, ground_truth=None, evidence=None):
        return EvaluationMetrics(
            context_precision=1.0, context_recall=1.0, faithfulness=1.0,
            answer_relevance=1.0, hit_rate=1.0, mrr=1.0, ndcg=1.0,
        )


@pytest.fixture
def client():
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_chat_spellcheck_output_feeds_into_rewrite(client):
    """Spellcheck must run BEFORE rewrite and rewrite must see the
    spell-corrected text, not the raw (possibly typo'd) original."""
    retrieval = _FakeRetrieval()
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: _FakeStore()
    app.dependency_overrides[deps.get_observability_service_dep] = lambda: _FakeObservability()
    app.dependency_overrides[deps.get_spell_corrector_service] = lambda: SpellCorrector(
        correct_fn=lambda q: "corrected query"
    )
    _rewriter = type("R", (), {"rewrite": lambda self, q: f"rewritten({q})"})()
    app.dependency_overrides[deps.get_query_rewriter_service] = lambda: _rewriter
    app.dependency_overrides[deps.get_retrieval_service] = lambda: retrieval
    app.dependency_overrides[deps.get_reranker_service] = lambda: _FakeReranker()
    app.dependency_overrides[deps.get_generation_service] = lambda: _FakeGeneration()
    app.dependency_overrides[deps.get_evaluation_service] = lambda: _FakeEvaluation()

    resp = client.post(
        "/api/chat",
        json={"query": "waht is X?", "collection_id": "col_1", "rewrite": True},
    )
    assert resp.status_code == 200
    # retrieval saw the rewrite's output, whose input was the CORRECTED text.
    assert retrieval.queries == ["rewritten(corrected query)"]


def test_chat_spellcheck_disabled_via_request_override(client):
    called = {"n": 0}

    class _CountingCorrector:
        def correct(self, query):
            called["n"] += 1
            return "SHOULD NOT BE USED"

    retrieval = _FakeRetrieval()
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: _FakeStore()
    app.dependency_overrides[deps.get_observability_service_dep] = lambda: _FakeObservability()
    app.dependency_overrides[deps.get_spell_corrector_service] = lambda: _CountingCorrector()
    app.dependency_overrides[deps.get_retrieval_service] = lambda: retrieval
    app.dependency_overrides[deps.get_reranker_service] = lambda: _FakeReranker()
    app.dependency_overrides[deps.get_generation_service] = lambda: _FakeGeneration()
    app.dependency_overrides[deps.get_evaluation_service] = lambda: _FakeEvaluation()

    resp = client.post(
        "/api/chat",
        json={"query": "waht is X?", "collection_id": "col_1", "spell_correct": False},
    )
    assert resp.status_code == 200
    assert called["n"] == 0
    assert retrieval.queries == ["waht is X?"]  # untouched


# -- LangGraph workflow: spellcheck node routing -----------------------------

class _GraphFakeObservability:
    def __init__(self):
        self.spans_started = []
        self.spans_data = {}

    def start_trace(self, **kw): pass
    def start_span(self, trace_id, name): self.spans_started.append(name)
    def end_span(self, trace_id, name, data): self.spans_data[name] = data
    def set_metrics(self, *a, **kw): pass
    def set_mcp_decision(self, *a, **kw): pass
    def finalize_trace(self, *a, **kw): pass


class _GraphFakeRetrieval:
    def __init__(self):
        self.queries = []

    def retrieve(self, query, collection_id, top_k, document_id=None, strategy=None):
        self.queries.append(query)
        return [make_chunk("c1", 0.9)]


def _passing_metrics():
    return EvaluationMetrics(
        context_precision=1.0, context_recall=1.0, faithfulness=1.0,
        answer_relevance=1.0, hit_rate=1.0, mrr=1.0, ndcg=1.0,
    )


def test_workflow_spellcheck_node_runs_before_retrieve_when_enabled():
    retrieval = _GraphFakeRetrieval()
    services = WorkflowServices(
        spell_corrector=SpellCorrector(correct_fn=lambda q: "corrected"),
        rewriter=type("R", (), {"rewrite": lambda self, q: q})(),
        retrieval=retrieval,
        reranker=_FakeReranker(),
        generation=_FakeGeneration(),
        evaluation=type("E", (), {"evaluate": lambda self, **kw: _passing_metrics()})(),
        mcp=MCPService(MCPThresholds(context_precision_min=0.0, faithfulness_min=0.5)),
        observability=_GraphFakeObservability(),
        settings=SimpleNamespace(
            top_k=5, retrieval_strategy=RetrievalStrategy.DENSE.value,
            spell_correction_enabled=True, query_rewriting_enabled=False,
            reranking_enabled=False, rerank_input_k=20, retrieval_candidate_k=20,
            llm_fallback_message_enabled=False,
        ),
    )
    graph = build_workflow_graph(services)
    initial_state = {
        "trace_id": "t1", "query": "waht is X?", "collection_id": "col_1",
        "document_id": None, "ground_truth": None, "mode": ExecutionMode.SYNC,
        "request_top_k": None, "request_strategy": None, "request_spell_correct": None,
        "request_rewrite": None, "request_rerank": None,
        "max_retry_loops": 1, "retry_count": 0, "latency": {},
    }
    final_state = graph.invoke(initial_state, config={"recursion_limit": 50})

    assert final_state["blocked"] is False
    assert retrieval.queries == ["corrected"]
    assert "spellcheck" in services.observability.spans_started
    assert services.observability.spans_data["spellcheck"] == {
        "original": "waht is X?", "corrected": "corrected",
    }


def test_workflow_spellcheck_node_skipped_when_disabled():
    retrieval = _GraphFakeRetrieval()
    services = WorkflowServices(
        spell_corrector=SpellCorrector(correct_fn=lambda q: "SHOULD NOT RUN"),
        rewriter=type("R", (), {"rewrite": lambda self, q: q})(),
        retrieval=retrieval,
        reranker=_FakeReranker(),
        generation=_FakeGeneration(),
        evaluation=type("E", (), {"evaluate": lambda self, **kw: _passing_metrics()})(),
        mcp=MCPService(MCPThresholds(context_precision_min=0.0, faithfulness_min=0.5)),
        observability=_GraphFakeObservability(),
        settings=SimpleNamespace(
            top_k=5, retrieval_strategy=RetrievalStrategy.DENSE.value,
            spell_correction_enabled=False, query_rewriting_enabled=False,
            reranking_enabled=False, rerank_input_k=20, retrieval_candidate_k=20,
            llm_fallback_message_enabled=False,
        ),
    )
    graph = build_workflow_graph(services)
    initial_state = {
        "trace_id": "t2", "query": "waht is X?", "collection_id": "col_1",
        "document_id": None, "ground_truth": None, "mode": ExecutionMode.SYNC,
        "request_top_k": None, "request_strategy": None, "request_spell_correct": None,
        "request_rewrite": None, "request_rerank": None,
        "max_retry_loops": 1, "retry_count": 0, "latency": {},
    }
    final_state = graph.invoke(initial_state, config={"recursion_limit": 50})

    assert retrieval.queries == ["waht is X?"]  # untouched
    assert "spellcheck" not in services.observability.spans_started


# ── The cheap gate in front of the LLM call ─────────────────────────────────
# Measured live before this gate existed: the spell-check LLM call cost
# 900-1380 ms on EVERY request, against a ~165 ms retrieval stage.

from app.services.query_rewriting.spellcheck_service import (  # noqa: E402
    looks_misspelled,
)


@pytest.mark.parametrize("query", [
    "What is machine learning?",
    "Explain supervised learning",
    "What are the main AI applications?",
    "Who coined the term Artificial Intelligence, and in what year?",
    "Compare PostgreSQL and MongoDB on indexing",
    "summarize the key findings",
])
def test_clean_queries_skip_the_llm_call(query):
    assert not looks_misspelled(query)


@pytest.mark.parametrize("query", [
    "wht is machne learnig?",
    "How do I recieve the adress?",
    "what is the seperate policy",
    "aaargh whaaat",
])
def test_misspelled_queries_still_reach_the_corrector(query):
    assert looks_misspelled(query)


def test_identifiers_and_acronyms_do_not_trigger_a_call():
    """The corrector is told to leave these alone, so their unfamiliarity is
    not a reason to pay for it."""
    assert not looks_misspelled("What does HTTP 429 mean for GPT-4o?")
    assert not looks_misspelled("Explain the RRF_K setting")


def test_the_gate_is_biased_towards_calling():
    """An unfamiliar lowercase word could be domain vocabulary or a typo, and
    only the LLM can tell — so it calls."""
    assert looks_misspelled("what is dharma?")


def test_empty_query_needs_no_call():
    assert not looks_misspelled("")
    assert not looks_misspelled("   ")


def test_gate_skips_the_call_end_to_end():
    calls = []

    def _never_called(query):
        calls.append(query)
        return query

    corrector = SpellCorrector(
        correct_fn=_never_called, settings=SimpleNamespace(spell_correction_gate_enabled=True)
    )
    assert corrector.correct("What is machine learning?") == "What is machine learning?"
    assert calls == [], "a clean query must not reach the LLM"
    assert corrector.last_call_skipped is True


def test_gate_still_corrects_a_real_typo():
    corrector = SpellCorrector(
        correct_fn=lambda q: "what is machine learning",
        settings=SimpleNamespace(spell_correction_gate_enabled=True),
    )
    assert corrector.correct("wht is machne learnig") == "what is machine learning"
    assert corrector.last_call_skipped is False


def test_gate_can_be_disabled_to_restore_unconditional_calls():
    calls = []
    corrector = SpellCorrector(
        correct_fn=lambda q: (calls.append(q), q)[1],
        settings=SimpleNamespace(spell_correction_gate_enabled=False),
    )
    corrector.correct("What is machine learning?")
    assert len(calls) == 1


# -- Corpus-vocabulary gate (known_word) ------------------------------------

def test_gate_skips_llm_for_a_word_the_corpus_contains():
    calls = []
    sc = SpellCorrector(correct_fn=lambda q: calls.append(q) or q,
                        settings=SimpleNamespace(spell_correction_gate_enabled=True))
    query = "explain the categorization scheme"
    sc.correct(query)
    assert calls, "precondition: the tokenizer gate alone flags this query"
    calls.clear()
    sc.correct(query, known_word=lambda w: w == "categorization")
    assert calls == [] and sc.last_call_skipped


def test_gate_still_calls_llm_for_an_unknown_word_or_a_failing_lookup():
    calls = []
    sc = SpellCorrector(correct_fn=lambda q: calls.append(q) or q,
                        settings=SimpleNamespace(spell_correction_gate_enabled=True))
    sc.correct("explain the categorizaton scheme", known_word=lambda w: False)
    assert len(calls) == 1

    def broken(word):
        raise RuntimeError("index unavailable")

    sc.correct("explain the categorizaton scheme", known_word=broken)
    assert len(calls) == 2


def test_contains_term_is_scoped_to_collection_and_readable_documents(tmp_path):
    from app.db.metadata_store import MetadataStore
    from app.models.schemas import Chunk

    def row(cid, text, doc, col):
        return Chunk(chunk_id=cid, document_id=doc, collection_id=col, page_number=1, text=text)

    store = MetadataStore(str(tmp_path / "m.db"))
    store.add_chunks_to_fts([
        row("c1", "the categorization of risks", "doc_a", "col_1"),
        row("c2", "nothing relevant here", "doc_b", "col_1"),
        row("c3", "zephyrine appears only elsewhere", "doc_c", "col_2"),
    ])
    assert store.contains_term("categorization", "col_1")
    assert store.contains_term("categorizations", "col_1")  # porter stem, as indexed
    assert not store.contains_term("zephyrine", "col_1")    # other collection
    # A word that only exists in a document the caller cannot read is not "known":
    # otherwise the gate's latency would reveal the restricted document's vocabulary.
    assert not store.contains_term("categorization", "col_1", document_ids=["doc_b"])
    assert store.contains_term("categorization", "col_1", document_ids=["doc_a", "doc_b"])
    assert not store.contains_term("categorization", "col_1", document_ids=[])
    # FTS syntax in the term is stripped, never executed.
    assert not store.contains_term('zq" OR "risks', "col_1")
    assert not store.contains_term('" *', "col_1")
