"""Query-aware retrieval (Step 2/3): planned retrieval's decomposition, document
resolution, version handling and bounds; the keyword/identifier channel; and the
scope-aware dense search.

Everything here runs offline against fakes, except the Chroma test, which uses a
real on-disk index (the behaviour it pins is a property of Chroma's filter).
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Optional

import pytest

from app.models.schemas import (
    NodeType, RetrievalPlan, RetrievalRoutingStrategy, RetrievalStrategy, RetrievedChunk,
)
from app.services.retrieval.planned_retrieval import (
    RetrievalLedger, run_planned_retrieval,
)
from app.services.retrieval.retrieval_service import RetrievalResult, RetrievalService


def _chunk(cid, doc, score=0.5, text=None, **kw):
    return RetrievedChunk(
        chunk_id=cid, document_id=doc, collection_id="col_1", page_number=1,
        text=text or f"text of {cid}", score=score, **kw,
    )


# -- planned retrieval: fakes ----------------------------------------------------------------

class _Resolver:
    """The DocumentResolver surface planned_retrieval uses."""

    def __init__(self, named=(), pinned=(), siblings=None, labels=None, sibling_map=None):
        self._res = SimpleNamespace(
            named=list(named), pinned=list(pinned), siblings=siblings or {}, scores={},
            telemetry=lambda: {"named": list(named), "pinned": list(pinned)},
        )
        self._labels = labels or {}
        self._sibling_map = sibling_map or {}

    def resolve(self, query, collection_id, allowed=None, **kw):
        return self._res

    def siblings_of(self, doc_ids, collection_id, allowed=None, query="", **kw):
        return {d: o for d, o in self._sibling_map.items() if d in doc_ids}

    def labels(self, collection_id, allowed=None):
        return [SimpleNamespace(id=i, filename=n) for i, n in self._labels.items()]


class _Retrieval:
    """retrieve_multimodal fake: a callable decides each call's chunks."""

    def __init__(self, fn, resolver=None, settings=None):
        self.fn = fn
        self.resolver = resolver
        self.settings = settings
        self.calls: list[dict] = []

    def retrieve_multimodal(self, query, collection_id, top_k, **kwargs):
        self.calls.append({"query": query, "top_k": top_k, **kwargs})
        out = self.fn(query, kwargs)
        if isinstance(out, Exception):
            raise out
        return RetrievalResult(chunks=[c.model_copy(deep=True) for c in out])


ON = SimpleNamespace(
    subquery_retrieval_enabled=True, document_mention_enabled=True, sibling_versions_enabled=True,
    max_retrieval_calls=8,
)


def _plan(**kw):
    return RetrievalPlan(**kw)


# -- decomposition ---------------------------------------------------------------------------------

def test_a_three_way_comparison_is_searched_once_per_subject_plus_the_question():
    by_name = {"Quillon": _chunk("q1", "dq"), "Vessel": _chunk("v1", "dv"), "Harbor": _chunk("h1", "dh")}

    def fn(query, kw):
        return [c for k, c in by_name.items() if k in query] if query.startswith(("Quillon", "Vessel", "Harbor")) else []

    retrieval = _Retrieval(fn, settings=ON)
    plan = _plan(retrieval_strategy=RetrievalRoutingStrategy.DUAL_ENTITY,
                 comparison_entities=["Quillon", "Vessel", "Harbor"])
    planned = run_planned_retrieval(
        retrieval, retrieval_plan=plan,
        query="Compare Quillon, Vessel and Harbor on regions", collection_id="col_1", top_k=5,
    )
    assert {c.chunk_id for c in planned.result.chunks} == {"q1", "v1", "h1"}
    assert [s.label for s in planned.subqueries] == ["Quillon", "Vessel", "Harbor"]
    by_id = {c.chunk_id: c for c in planned.result.chunks}
    assert by_id["q1"].subqueries == [0] and by_id["v1"].subqueries == [1] and by_id["h1"].subqueries == [2]
    for call in retrieval.calls[1:]:
        assert sum(name in call["query"] for name in ("Quillon", "Vessel", "Harbor")) == 1


def test_every_subject_survives_the_cut_even_when_one_dominates():
    a_chunks = [_chunk(f"a{i}", f"da{i}", 0.9 - i / 100) for i in range(8)]
    b_chunk = _chunk("b1", "db", 0.3)

    def fn(query, kw):
        if query.startswith("Alpha"):
            return a_chunks
        if query.startswith("Beta"):
            return [b_chunk]
        return a_chunks  # the whole question ranks Alpha's chunks first

    retrieval = _Retrieval(fn, settings=ON)
    plan = _plan(retrieval_strategy=RetrievalRoutingStrategy.DUAL_ENTITY, comparison_entities=["Alpha", "Beta"])
    planned = run_planned_retrieval(
        retrieval, retrieval_plan=plan, query="compare Alpha and Beta on cost", collection_id="col_1", top_k=4,
    )
    assert "b1" in {c.chunk_id for c in planned.result.chunks}


def test_clauses_of_a_compound_question_each_get_a_search():
    retrieval = _Retrieval(lambda q, kw: [_chunk("c_" + q[:6].replace(" ", "_"), "d")], settings=ON)
    planned = run_planned_retrieval(
        retrieval, retrieval_plan=_plan(),
        query="What does an extra seat cost per month, and what is the overage price per additional million API calls?",
        collection_id="col_1", top_k=5,
    )
    assert [s.kind for s in planned.subqueries] == ["clause", "clause"]


def test_a_plain_question_returns_the_base_result_untouched():
    base = [_chunk("c1", "d1", 0.031), _chunk("c2", "d2", 0.029)]
    retrieval = _Retrieval(lambda q, kw: base, resolver=_Resolver(), settings=ON)
    planned = run_planned_retrieval(
        retrieval, retrieval_plan=_plan(), query="What is the refund window?", collection_id="col_1", top_k=5,
    )
    assert [(c.chunk_id, c.score) for c in planned.result.chunks] == [("c1", 0.031), ("c2", 0.029)]
    assert len(retrieval.calls) == 1 and planned.hops == [] and planned.subqueries == []


# -- bounds ------------------------------------------------------------------------------------------

def test_the_ledger_refuses_a_repeated_query_and_caps_total_calls():
    ledger = RetrievalLedger(max_calls=3)
    assert ledger.admit("Same  Query") and not ledger.admit("same query")      # normalised duplicate
    assert ledger.admit("same query", "doc_1")                                 # a different scope is not a repeat
    assert ledger.admit("other") and not ledger.admit("one more")             # budget of 3 spent
    assert ledger.calls == 3 and len(ledger.refused) == 2


def test_the_call_budget_bounds_a_wide_plan():
    retrieval = _Retrieval(lambda q, kw: [_chunk("c" + str(len(q)), "d")],
                           settings=SimpleNamespace(**{**ON.__dict__, "max_retrieval_calls": 2}))
    plan = _plan(retrieval_strategy=RetrievalRoutingStrategy.DUAL_ENTITY, comparison_entities=["Aa", "Bb", "Cc", "Dd"])
    planned = run_planned_retrieval(retrieval, retrieval_plan=plan, query="compare Aa Bb Cc Dd", collection_id="col_1", top_k=5)
    assert len(retrieval.calls) == 2
    assert planned.telemetry_extra["ledger"]["refused"], "the refusals are reported, not silent"


def test_a_second_hop_that_repeats_the_original_search_is_skipped():
    retrieval = _Retrieval(lambda q, kw: [_chunk("h1", "d")], settings=ON)

    class Planner:
        def next_hop_query(self, query, chunks):
            return "  ORIGINAL   question "

    planned = run_planned_retrieval(
        retrieval, retrieval_plan=_plan(retrieval_strategy=RetrievalRoutingStrategy.MULTI_HOP),
        multi_hop_planner=Planner(), query="original question", collection_id="col_1", top_k=5,
    )
    assert len(retrieval.calls) == 1 and len(planned.hops) == 1


def test_second_hop_evidence_is_kept_through_the_trim_even_though_it_ranks_low():
    hop1 = [_chunk(f"p{i}", f"dp{i}", 0.9 - i / 100) for i in range(6)]
    hop2 = [_chunk("bridge", "dbridge", 0.2)]
    retrieval = _Retrieval(lambda q, kw: hop2 if "pager" in q else hop1, settings=ON)

    class Planner:
        def next_hop_query(self, query, chunks):
            return "psec-oncall pager group lead"

    planned = run_planned_retrieval(
        retrieval, retrieval_plan=_plan(retrieval_strategy=RetrievalRoutingStrategy.MULTI_HOP),
        multi_hop_planner=Planner(), query="who is paged on a key leak", collection_id="col_1", top_k=3,
    )
    ids = [c.chunk_id for c in planned.result.chunks]
    assert "bridge" in ids, "the hop-2 chunk is the bridge to the answer; the trim must not drop it"
    assert planned.subqueries[-1].kind == "hop"


# -- failure containment ------------------------------------------------------------------------------

def test_a_failed_subsearch_does_not_fail_the_request():
    def fn(query, kw):
        if query.startswith("Beta"):
            return RuntimeError("index hiccup")
        return [_chunk("a1", "da")]

    retrieval = _Retrieval(fn, settings=ON)
    plan = _plan(retrieval_strategy=RetrievalRoutingStrategy.DUAL_ENTITY, comparison_entities=["Alpha", "Beta"])
    planned = run_planned_retrieval(retrieval, retrieval_plan=plan, query="compare Alpha and Beta", collection_id="col_1", top_k=5)
    assert {c.chunk_id for c in planned.result.chunks} == {"a1"}
    assert any("error" in h for h in planned.hops)


def test_a_failed_question_search_is_a_real_failure():
    retrieval = _Retrieval(lambda q, kw: RuntimeError("down") if q.startswith("compare") else [_chunk("x", "d")], settings=ON)
    plan = _plan(retrieval_strategy=RetrievalRoutingStrategy.DUAL_ENTITY, comparison_entities=["Alpha", "Beta"])
    with pytest.raises(RuntimeError):
        run_planned_retrieval(retrieval, retrieval_plan=plan, query="compare Alpha and Beta", collection_id="col_1", top_k=5)


# -- cross-document -------------------------------------------------------------------------------------

def test_a_cross_document_question_searches_each_document_it_names_and_keeps_one_chunk_of_each():
    dominant = [_chunk(f"q{i}", "doc_q", 0.9 - i / 100) for i in range(6)]
    vessel = [_chunk("v1", "doc_v", 0.2)]

    def fn(query, kw):
        if kw.get("document_id") == "doc_v":
            return vessel
        if kw.get("document_id") == "doc_q":
            return dominant[:2]
        return dominant

    resolver = _Resolver(named=["doc_q", "doc_v"], labels={"doc_q": "quillon.pdf", "doc_v": "vessel.pdf"})
    retrieval = _Retrieval(fn, resolver=resolver, settings=ON)
    plan = _plan(retrieval_strategy=RetrievalRoutingStrategy.CROSS_DOCUMENT)
    planned = run_planned_retrieval(
        retrieval, retrieval_plan=plan, query="Which regions do both products support?", collection_id="col_1", top_k=3,
    )
    docs = {c.document_id for c in planned.result.chunks}
    assert docs == {"doc_q", "doc_v"}
    assert [s.kind for s in planned.subqueries] == ["document", "document"]
    assert {s.label for s in planned.subqueries} == {"quillon.pdf", "vessel.pdf"}


def test_cross_document_with_one_document_in_hand_searches_only_the_others_never_beyond_authorization():
    only_a = [_chunk("a1", "doc_a", 0.9)]
    other = [_chunk("b1", "doc_b", 0.4)]
    seen_access = []

    def fn(query, kw):
        access = kw.get("access")
        seen_access.append(getattr(access, "allowed_document_ids", None))
        allowed = getattr(access, "allowed_document_ids", None)
        return other if allowed is not None and "doc_b" in allowed and "doc_a" not in allowed else only_a

    resolver = _Resolver(labels={"doc_a": "a.pdf", "doc_b": "b.pdf", "doc_x": "secret.pdf"})
    retrieval = _Retrieval(fn, resolver=resolver, settings=ON)
    caller = SimpleNamespace(allowed_document_ids=frozenset({"doc_a", "doc_b"}), tenant_id="t")
    plan = _plan(retrieval_strategy=RetrievalRoutingStrategy.CROSS_DOCUMENT)
    planned = run_planned_retrieval(
        retrieval, retrieval_plan=plan, query="what do the documents say about retention", collection_id="col_1",
        top_k=5, access=caller,
    )
    assert {c.document_id for c in planned.result.chunks} == {"doc_a", "doc_b"}
    narrowed = [a for a in seen_access if a is not None and "doc_a" not in a]
    assert narrowed and all(a <= {"doc_a", "doc_b"} for a in narrowed), "narrowing may only shrink the caller's scope"


# -- versions ----------------------------------------------------------------------------------------------

def test_other_versions_ride_with_the_matched_one_and_are_not_ranked():
    v1 = _chunk("r1", "doc_v1", 0.9, text="refund within 14 days")
    v2 = _chunk("r2", "doc_v2", 0.1, text="refund within 30 days")

    def fn(query, kw):
        return [v2] if kw.get("document_id") == "doc_v2" else [v1]

    resolver = _Resolver(sibling_map={"doc_v1": ["doc_v2"]}, labels={"doc_v1": "p_v1.docx", "doc_v2": "p_v2.docx"})
    retrieval = _Retrieval(fn, resolver=resolver, settings=ON)
    planned = run_planned_retrieval(
        retrieval, retrieval_plan=_plan(), query="what is the refund window", collection_id="col_1", top_k=5,
    )
    by_id = {c.chunk_id: c for c in planned.result.chunks}
    assert set(by_id) == {"r1", "r2"}
    sibling = by_id["r2"]
    # Attached context, not a ranked hit: the reranker holds it out of scoring (so
    # its low relevance cannot drop it) and keeps it iff its parent survives.
    assert sibling.retrieved_via == "graph" and sibling.graph_rel_type == "other_version"
    assert sibling.graph_parent_id == "r1"


def test_a_question_that_picks_a_version_does_not_pull_in_its_siblings():
    retrieval = _Retrieval(lambda q, kw: [_chunk("r1", "doc_v1", 0.9)],
                           resolver=_Resolver(sibling_map={}, named=["doc_v1"], pinned=["doc_v1"]), settings=ON)
    planned = run_planned_retrieval(
        retrieval, retrieval_plan=_plan(), query="under version 1.0 what is the window", collection_id="col_1", top_k=5,
    )
    assert {c.document_id for c in planned.result.chunks} == {"doc_v1"}
    assert all(c["document_id"] == "doc_v1" for c in retrieval.calls if "document_id" in c and c["document_id"])


def test_a_document_the_user_pinned_is_never_widened():
    retrieval = _Retrieval(lambda q, kw: [_chunk("r1", "doc_v1")],
                           resolver=_Resolver(sibling_map={"doc_v1": ["doc_v2"]}, named=["doc_v2"]), settings=ON)
    run_planned_retrieval(retrieval, retrieval_plan=_plan(), query="window?", collection_id="col_1", top_k=5, document_id="doc_v1")
    assert len(retrieval.calls) == 1


def test_sibling_handling_is_off_when_its_switch_is_off():
    off = SimpleNamespace(**{**ON.__dict__, "sibling_versions_enabled": False, "document_mention_enabled": False})
    retrieval = _Retrieval(lambda q, kw: [_chunk("r1", "doc_v1")],
                           resolver=_Resolver(sibling_map={"doc_v1": ["doc_v2"]}), settings=off)
    run_planned_retrieval(retrieval, retrieval_plan=_plan(), query="window?", collection_id="col_1", top_k=5)
    assert len(retrieval.calls) == 1


# -- tables -------------------------------------------------------------------------------------------------

def test_a_table_question_adds_a_table_only_search():
    table = _chunk("t1", "d", 0.4, node_type=NodeType.TABLE)
    retrieval = _Retrieval(lambda q, kw: [table] if kw.get("modalities") else [_chunk("p1", "d", 0.6)], settings=ON)
    planned = run_planned_retrieval(
        retrieval, retrieval_plan=_plan(wants_tables=True), query="how many seats does Business include",
        collection_id="col_1", top_k=5,
    )
    assert {c.chunk_id for c in planned.result.chunks} == {"p1", "t1"}
    assert any(c.get("modalities") == [NodeType.TABLE] for c in retrieval.calls)


def test_an_explicit_modality_filter_is_not_overridden():
    retrieval = _Retrieval(lambda q, kw: [_chunk("i1", "d")], settings=ON)
    run_planned_retrieval(
        retrieval, retrieval_plan=_plan(wants_tables=True), query="seats?", collection_id="col_1", top_k=5,
        modalities=[NodeType.IMAGE],
    )
    assert all(c.get("modalities") == [NodeType.IMAGE] for c in retrieval.calls)


# -- RetrievalService: the keyword / identifier channel --------------------------------------------------------

class _Vectors:
    def __init__(self, results):
        self.results = results
        self.calls = []

    def search(self, query_embedding, top_k, collection_id, document_id=None, embedding_version=None,
               node_types=None, document_ids=None):
        self.calls.append({"top_k": top_k, "document_ids": document_ids})
        out = [c for c in self.results if document_ids is None or c.document_id in document_ids]
        return [c.model_copy(deep=True) for c in out[:top_k]]


class _Meta:
    """Keyword store that records the MATCH expression of every call."""

    def __init__(self, by_match=None, count=None):
        self.by_match = by_match or {}
        self.matches: list[Optional[str]] = []
        self._count = count or {}

    def search_fts(self, query, collection_id, document_id=None, top_k=10, node_types=None,
                   document_ids=None, match=None):
        self.matches.append(match)
        for needle, chunks in self.by_match.items():
            if match and needle in match:
                return [c.model_copy(deep=True) for c in chunks[:top_k]]
        return []

    def count_chunks(self, collection_id, document_ids=None):
        if document_ids is None:
            return self._count.get("total", 0)
        return self._count.get("permitted", 0)


def _settings(**kw):
    base = dict(
        retrieval_strategy=RetrievalStrategy.HYBRID_RRF.value, retrieval_candidate_k=20, rrf_k=60,
        dense_weight=0.5, sparse_weight=0.5, embedding_version="v", keyword_query_cleaning=True,
        exact_match_enabled=True, exact_match_weight=2.0,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_function_words_are_stripped_from_the_keyword_expression():
    meta = _Meta()
    RetrievalService(_Vectors([]), meta, settings=_settings()).retrieve("What is the refund window?", "c", top_k=5)
    assert meta.matches == ["refund OR window"]


def test_an_identifier_is_searched_as_a_phrase_and_outranks_a_lookalike():
    lookalike = _chunk("gw", "d_gw", text="ERR_GW_4031 gateway token malformed")
    exact = _chunk("kq", "d_kq", text="ERR_KQ_4031 key revoked or expired")
    meta = _Meta(by_match={'"err kq 4031"': [exact], "err": [lookalike, exact]})
    # Dense side prefers the lookalike, as embedding models tend to for near-identical codes.
    service = RetrievalService(_Vectors([lookalike, exact]), meta, settings=_settings())
    results = service.retrieve("What does error code ERR_KQ_4031 mean?", "c", top_k=5)
    assert any(m and m.startswith('"err kq 4031"') for m in meta.matches)
    assert results[0].chunk_id == "kq"


def test_legacy_settings_keep_the_legacy_call_shape():
    """A partial settings object that predates the feature gets exactly the old query."""
    meta = _Meta()
    legacy = SimpleNamespace(retrieval_strategy="hybrid_rrf", retrieval_candidate_k=20, rrf_k=60,
                             dense_weight=.5, sparse_weight=.5, embedding_version="v")
    RetrievalService(_Vectors([]), meta, settings=legacy).retrieve("What is ERR_KQ_4031?", "c", top_k=5)
    assert meta.matches == [None]


def test_a_store_that_does_not_accept_match_still_works():
    class Old:
        def search_fts(self, query, collection_id, document_id=None, top_k=10, node_types=None, document_ids=None):
            return []
    assert RetrievalService(_Vectors([]), Old(), settings=_settings()).retrieve("What is the window?", "c", top_k=5) == []


# -- RetrievalService: scope-aware dense search ----------------------------------------------------------------------

def _corpus_chunks():
    return [_chunk(f"c{i}", "doc_other", 0.1 + i / 100) for i in range(30)] + [
        _chunk("mine1", "doc_mine", 0.9), _chunk("mine2", "doc_mine", 0.91)]


def test_a_small_allow_list_is_pushed_into_the_vector_search():
    vectors = _Vectors(_corpus_chunks())
    meta = _Meta(count={"permitted": 40, "total": 4000})
    service = RetrievalService(vectors, meta, settings=_settings(dense_prefilter_max_chunks=3000))
    scope = SimpleNamespace(allowed_document_ids=frozenset({"doc_mine"}), tenant_id="t")
    results = service.retrieve("anything about retention", "c", top_k=5, access=scope,
                               strategy=RetrievalStrategy.DENSE)
    assert vectors.calls[0]["document_ids"] == ["doc_mine"]
    assert {c.document_id for c in results} == {"doc_mine"}


def test_without_the_prefilter_a_restricted_callers_dense_side_comes_back_empty():
    """The defect this fixes: ANN returns the global top-k, nearly all of it in
    documents the caller may not read, and the (correct) backstop discards it."""
    vectors = _Vectors(_corpus_chunks()[:30] + _corpus_chunks()[30:])
    ordering_hostile = _Vectors([c for c in _corpus_chunks() if c.document_id == "doc_other"] +
                                [c for c in _corpus_chunks() if c.document_id == "doc_mine"])
    meta = _Meta(count={"permitted": 40, "total": 4000})
    scope = SimpleNamespace(allowed_document_ids=frozenset({"doc_mine"}), tenant_id="t")

    class NoFilterStore(_Vectors):
        def search(self, query_embedding, top_k, collection_id, document_id=None, embedding_version=None,
                   node_types=None):  # a store that cannot take a document set
            return super().search(query_embedding, top_k, collection_id)

    service = RetrievalService(NoFilterStore(ordering_hostile.results), meta,
                               settings=_settings(dense_prefilter_max_chunks=3000, retrieval_candidate_k=10))
    results = service.retrieve("anything", "c", top_k=5, access=scope, strategy=RetrievalStrategy.DENSE)
    assert results == []   # reproduced: the permitted chunks sit beyond the global top-k


def test_a_large_allow_list_over_fetches_in_proportion_instead_of_filtering():
    vectors = _Vectors(_corpus_chunks())
    meta = _Meta(count={"permitted": 6000, "total": 12000})
    service = RetrievalService(vectors, meta, settings=_settings(dense_prefilter_max_chunks=3000, retrieval_candidate_k=10))
    scope = SimpleNamespace(allowed_document_ids=frozenset({"doc_mine"}), tenant_id="t")
    service.retrieve("anything", "c", top_k=5, access=scope, strategy=RetrievalStrategy.DENSE)
    assert vectors.calls[0]["document_ids"] is None
    assert vectors.calls[0]["top_k"] == 5 * 2, "total/permitted = 2 -> fetch twice as many"


def test_an_unrestricted_caller_is_unaffected():
    vectors = _Vectors(_corpus_chunks())
    service = RetrievalService(vectors, _Meta(count={"permitted": 1, "total": 9}), settings=_settings(dense_prefilter_max_chunks=3000))
    service.retrieve("anything", "c", top_k=5, strategy=RetrievalStrategy.DENSE)
    assert vectors.calls[0]["document_ids"] is None and vectors.calls[0]["top_k"] == 5


# -- a real Chroma index ---------------------------------------------------------------------------------------------

def test_chroma_document_prefilter_is_exact_for_a_small_allow_list(tmp_path):
    from app.db.vector_store import ChromaVectorStore, hnsw_metadata
    from app.models.schemas import Chunk

    store = ChromaVectorStore(
        str(tmp_path / "chroma"),
        hnsw_metadata(SimpleNamespace(hnsw_space="ip", hnsw_construction_ef=200, hnsw_m=32, hnsw_search_ef=100)),
        partitioned=True, default_embedding_version="v@3",
    )
    chunks, vectors = [], []
    for i in range(60):
        chunks.append(Chunk(chunk_id=f"o{i}", document_id="doc_other", collection_id="c", page_number=1, text=f"o{i}"))
        vectors.append([1.0, 0.01 * i, 0.0])           # all close to the query
    for i in range(2):
        chunks.append(Chunk(chunk_id=f"m{i}", document_id="doc_mine", collection_id="c", page_number=1, text=f"m{i}"))
        vectors.append([0.0, 0.2 + 0.05 * i, 1.0])     # far from the query
    store.add(chunks, vectors, "v@3")

    query = [1.0, 0.0, 0.0]
    unfiltered = store.search(query, 10, "c", embedding_version="v@3")
    assert not any(r.document_id == "doc_mine" for r in unfiltered)       # the failure mode
    scoped = store.search(query, 10, "c", embedding_version="v@3", document_ids=["doc_mine"])
    assert {r.chunk_id for r in scoped} == {"m0", "m1"}
    assert store.search(query, 10, "c", embedding_version="v@3", document_ids=[]) == []


# -- authorization across the new retrieval paths --------------------------------------------------------------------

def test_every_planned_search_carries_the_callers_access_scope():
    """Sub-queries, document-scoped searches, table passes and sibling lookups all
    go through the same retriever with the SAME access object: none can widen it."""
    caller = SimpleNamespace(allowed_document_ids=frozenset({"doc_v1", "doc_v2"}), tenant_id="t")
    resolver = _Resolver(named=["doc_v1"], sibling_map={"doc_v1": ["doc_v2"]}, labels={"doc_v1": "a_v1", "doc_v2": "a_v2"})
    retrieval = _Retrieval(lambda q, kw: [_chunk("r1", "doc_v1")] if not kw.get("document_id") == "doc_v2" else [_chunk("r2", "doc_v2")],
                           resolver=resolver, settings=ON)
    plan = _plan(retrieval_strategy=RetrievalRoutingStrategy.DUAL_ENTITY, comparison_entities=["Aa", "Bb"], wants_tables=True)
    run_planned_retrieval(retrieval, retrieval_plan=plan, query="compare Aa and Bb on price", collection_id="col_1",
                          top_k=5, access=caller)
    assert len(retrieval.calls) >= 5
    assert all(c["access"] is caller for c in retrieval.calls)


def test_a_version_the_caller_may_not_read_is_neither_named_nor_searched():
    from app.services.retrieval.document_resolver import DocumentResolver

    store = _CorpusStore([
        {"id": "r1", "filename": "refund_policy_v1.docx", "head": "Refund Policy Version 1.0"},
        {"id": "r2", "filename": "refund_policy_v2.docx", "head": "Refund Policy Version 2.0"},
        {"id": "x", "filename": "other_a.docx", "head": "Other A"}, {"id": "y", "filename": "other_b.docx", "head": "Other B"},
    ])
    resolver = DocumentResolver(store)
    assert resolver.siblings_of(["r1"], "c", allowed_document_ids={"r1", "x", "y"}, query="refund window") == {}
    assert resolver.siblings_of(["r1"], "c", query="refund window") == {"r1": ["r2"]}
    named = resolver.resolve("refund policy", "c", allowed_document_ids={"r1", "x", "y"}).named
    assert "r2" not in named


class _CorpusStore:
    def __init__(self, rows):
        self.rows = rows

    def document_labels(self, collection_id, document_ids=None):
        return [r for r in self.rows if document_ids is None or r["id"] in set(document_ids)]


def test_planned_retrieval_over_the_real_service_never_returns_an_unauthorized_document(monkeypatch):
    monkeypatch.setattr("app.services.retrieval.retrieval_service.embed_text", lambda q: [0.1, 0.2])
    mine = _chunk("mine", "doc_mine", 0.4, text="Quillon Stream price 0.18")
    secret = _chunk("secret", "doc_secret", 0.9, text="Quillon Stream price SECRET")

    class Vectors(_Vectors):
        pass

    class Meta(_Meta):
        def search_fts(self, query, collection_id, document_id=None, top_k=10, node_types=None,
                       document_ids=None, match=None):
            rows = [secret, mine]
            if document_ids is not None:
                rows = [c for c in rows if c.document_id in set(document_ids)]
            return [c.model_copy(deep=True) for c in rows]

    service = RetrievalService(Vectors([secret, mine]), Meta(), settings=_settings())
    caller = SimpleNamespace(allowed_document_ids=frozenset({"doc_mine"}), tenant_id="t")
    plan = _plan(retrieval_strategy=RetrievalRoutingStrategy.DUAL_ENTITY, comparison_entities=["Quillon Stream", "Vessel Batch"])
    planned = run_planned_retrieval(
        service, retrieval_plan=plan, query="Compare Quillon Stream and Vessel Batch on price",
        collection_id="col_1", top_k=5, access=caller,
    )
    assert planned.result.chunks and {c.document_id for c in planned.result.chunks} == {"doc_mine"}


# -- no strategy is declared but unimplemented ---------------------------------------------------------------------------

#: Handled before retrieval, not by the dispatcher: a summarization question is
#: answered from a stored summary (app/services/routing/summary_router.py, called by
#: the endpoint), and STANDARD is the plain search by definition.
HANDLED_UPSTREAM = {RetrievalRoutingStrategy.STANDARD, RetrievalRoutingStrategy.DOCUMENT_SUMMARY}


class _Multi:
    def next_hop_query(self, query, chunks):
        return "second hop about the bridge entity"


def _searches_for(strategy, named=()):
    """Run one question under `strategy` and return what was actually searched.
    `named` are documents the question mentions (none by default, so the strategy
    alone is what is being exercised)."""
    resolver = _Resolver(named=list(named), labels={"doc_a": "a.pdf", "doc_b": "b.pdf"})
    retrieval = _Retrieval(lambda q, kw: [_chunk("c_" + str(abs(hash((q, kw.get("document_id"), str(kw.get("modalities")))))), "doc_a")],
                           resolver=resolver, settings=ON)
    plan = _plan(retrieval_strategy=strategy, comparison_entities=["Alpha", "Beta"] if strategy == RetrievalRoutingStrategy.DUAL_ENTITY else [])
    run_planned_retrieval(retrieval, retrieval_plan=plan, multi_hop_planner=_Multi(),
                          query="what do both products say about price", collection_id="col_1", top_k=5)
    return retrieval.calls


@pytest.mark.parametrize("strategy", [s for s in RetrievalRoutingStrategy if s not in HANDLED_UPSTREAM])
def test_every_routing_strategy_changes_what_is_searched(strategy):
    calls = _searches_for(strategy)
    plain = 1
    assert len(calls) > plain, f"{strategy.value} is declared but retrieves exactly like a plain search"


def test_the_strategies_that_dispatch_changes_are_exactly_the_documented_ones():
    changed = {s for s in RetrievalRoutingStrategy if len(_searches_for(s)) > 1}
    assert changed == set(RetrievalRoutingStrategy) - HANDLED_UPSTREAM


def test_each_strategy_searches_what_its_name_promises():
    by = {s: _searches_for(s) for s in RetrievalRoutingStrategy}
    by[RetrievalRoutingStrategy.CROSS_DOCUMENT] = _searches_for(RetrievalRoutingStrategy.CROSS_DOCUMENT, named=("doc_a", "doc_b"))
    assert any(c.get("modalities") == [NodeType.TABLE] for c in by[RetrievalRoutingStrategy.TABLE_ANALYSIS])
    assert any(c.get("modalities") == [NodeType.TABLE] for c in by[RetrievalRoutingStrategy.CALCULATION])
    assert any(c.get("modalities") == [NodeType.IMAGE] for c in by[RetrievalRoutingStrategy.IMAGE_ANALYSIS])
    assert {c.get("document_id") for c in by[RetrievalRoutingStrategy.CROSS_DOCUMENT]} >= {"doc_a", "doc_b"}
    assert any("second hop" in c["query"] for c in by[RetrievalRoutingStrategy.MULTI_HOP])
    assert len([c for c in by[RetrievalRoutingStrategy.DUAL_ENTITY] if c["query"].startswith(("Alpha", "Beta"))]) == 2
    assert len(by[RetrievalRoutingStrategy.STANDARD]) == 1


# -- merge policy: complementary sub-queries are interleaved, presence searches sit behind the head -------------------

def test_subquery_results_are_interleaved_so_look_alikes_found_by_every_list_do_not_bury_the_real_documents():
    """Seen live on 'Compare the delivery guarantees of Quillon Stream and Vessel Batch':
    generic datasheets appeared in the question's list AND both subjects' lists, so
    summed reciprocal ranks put them first and the two real datasheets 10th and 11th."""
    generic = [_chunk(f"g{i}", f"dg{i}") for i in range(1, 6)]

    def fn(query, kw):
        if query.startswith("Aa"):
            return [_chunk("a1", "da")] + generic
        if query.startswith("Bb"):
            return [_chunk("b1", "db")] + generic
        return generic

    retrieval = _Retrieval(fn, settings=ON)
    plan = _plan(retrieval_strategy=RetrievalRoutingStrategy.DUAL_ENTITY, comparison_entities=["Aa", "Bb"])
    planned = run_planned_retrieval(retrieval, retrieval_plan=plan, query="compare Aa and Bb on price", collection_id="col_1", top_k=8)
    head = [c.chunk_id for c in planned.result.chunks][:4]
    assert "a1" in head and "b1" in head, head


def test_a_named_document_is_added_behind_the_head_it_does_not_displace_the_questions_own_results():
    primary = [_chunk(f"p{i}", f"dp{i}") for i in range(10)]
    named = _chunk("named", "doc_named")
    retrieval = _Retrieval(lambda q, kw: [named] if kw.get("document_id") == "doc_named" else primary,
                           resolver=_Resolver(named=["doc_named"], labels={"doc_named": "n.pdf"}), settings=ON)
    planned = run_planned_retrieval(retrieval, retrieval_plan=_plan(), query="what does n say", collection_id="col_1", top_k=10)
    ids = [c.chunk_id for c in planned.result.chunks]
    assert ids[:6] == [f"p{i}" for i in range(6)] and ids[6] == "named"


def test_a_version_the_question_chose_ranks_with_the_question_not_behind_it():
    base = [_chunk(f"p{i}", f"dp{i}") for i in range(10)]
    chosen = _chunk("chosen", "doc_v1")
    retrieval = _Retrieval(lambda q, kw: [chosen] if kw.get("document_id") == "doc_v1" else base,
                           resolver=_Resolver(named=["doc_v1"], pinned=["doc_v1"], labels={"doc_v1": "p_v1"}), settings=ON)
    planned = run_planned_retrieval(retrieval, retrieval_plan=_plan(), query="under version 1.0 what is x", collection_id="col_1", top_k=10)
    ids = [c.chunk_id for c in planned.result.chunks]
    assert ids.index("chosen") < 3


# -- the resolver names a document by its NAME, not by what its first paragraph happens to say --------------------------

def test_a_documents_opening_prose_does_not_make_it_a_mention():
    from app.services.retrieval.document_resolver import DocumentResolver, label_tokens

    assert "business" not in label_tokens("vendor_payment_policy.docx",
                                          "Vendor Payment Policy\nApproved invoices are paid within 30 business days.")
    assert "pol-rf-2024-03" in label_tokens("refund_policy_v2.docx",
                                            "Refund Policy - Version 2.0\nPolicy code: POL-RF-2024-03. Effective March 2024.")
    store = _CorpusStore([
        {"id": "v", "filename": "vendor_payment_policy.docx", "head": "Vendor Payment Policy\nInvoices are paid within 30 business days."},
        {"id": "r", "filename": "refund_policy.docx", "head": "Refund Policy\nRefunds are issued within 7 business days."},
        {"id": "a", "filename": "alpha.pdf", "head": "Alpha\nsomething"}, {"id": "b", "filename": "beta.pdf", "head": "Beta\nsomething"},
    ])
    named = DocumentResolver(store).resolve("How many business days does it take to issue an approved refund?", "c").named
    assert "v" not in named, "an unrelated policy that merely contains the words must not be 'named'"
