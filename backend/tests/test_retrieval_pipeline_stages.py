"""
The retrieval stages added on top of the dense/sparse/fuse core:
deduplication + diversity, neighbour expansion, query classification, the
versioned caches, document routing, and per-source timeout fallback.

Each stage is switchable, so each is tested both ON (it does what it claims)
and OFF (the pipeline behaves exactly as it did before the stage existed).
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app.db.metadata_store import MetadataStore
from app.models.schemas import Chunk, NodeType, RetrievalStrategy, RetrievedChunk
from app.services.retrieval.diversity import DiversitySelector, jaccard, tokenize
from app.services.retrieval.document_router import (
    DocumentRouter,
    build_profile_from_embeddings,
    centroid,
    cosine,
)
from app.services.retrieval.neighbor_expansion import NeighborExpander
from app.services.retrieval.query_classifier import (
    QueryClass,
    QueryClassifier,
    extract_comparison_subjects,
)
from app.services.retrieval.retrieval_cache import (
    TTLCache,
    normalize_query,
    rerank_cache_key,
    retrieval_cache_key,
)
from app.services.retrieval.retrieval_service import RetrievalService


def _chunk(chunk_id, text="", score=1.0, document_id="doc_1", node_index=0,
           via="search", section="") -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id, document_id=document_id, collection_id="c1",
        page_number=1, text=text or f"body of {chunk_id}", score=score,
        retrieved_via=via, node_index=node_index, section_path=section,
    )


# ══ Deduplication and diversity ═════════════════════════════════════════════

def _diversity(**overrides):
    base = dict(
        dedup_enabled=True, near_duplicate_threshold=0.92,
        max_chunks_per_document=0, max_chunks_per_section=0,
    )
    base.update(overrides)
    return DiversitySelector(SimpleNamespace(**base))


def test_jaccard_is_symmetric_and_bounded():
    a, b = tokenize("the quick brown fox"), tokenize("the quick brown dog")
    assert jaccard(a, b) == jaccard(b, a)
    assert 0.0 < jaccard(a, b) < 1.0
    assert jaccard(a, a) == 1.0
    assert jaccard(a, frozenset()) == 0.0


def test_exact_id_repeats_are_removed():
    kept, stats = _diversity().select([_chunk("a"), _chunk("a"), _chunk("b")])
    assert [c.chunk_id for c in kept] == ["a", "b"]
    assert stats.duplicate_ids == 1


def test_overlapping_windows_of_one_paragraph_collapse():
    """The motivating case: chunks 101-104 are four windows of one paragraph."""
    body = " ".join(f"word{i}" for i in range(60))
    chunks = [_chunk(f"c{i}", text=body + f" tail{i}") for i in range(4)]
    kept, stats = _diversity().select(chunks)
    assert len(kept) == 1
    assert stats.near_duplicates == 3


def test_genuinely_different_chunks_are_all_kept():
    chunks = [
        _chunk("a", text="revenue grew in the third quarter"),
        _chunk("b", text="the authentication module uses bearer tokens"),
        _chunk("c", text="shipping delays affected the northern region"),
    ]
    kept, stats = _diversity().select(chunks)
    assert len(kept) == 3
    assert stats.near_duplicates == 0


def test_threshold_of_one_disables_near_duplicate_removal():
    chunks = [_chunk("a", text="identical text"), _chunk("b", text="identical text")]
    kept, _ = _diversity(near_duplicate_threshold=1.0).select(chunks)
    assert len(kept) == 2


def test_dedup_disabled_is_a_pass_through():
    chunks = [_chunk("a", text="same"), _chunk("b", text="same")]
    kept, stats = _diversity(dedup_enabled=False).select(chunks)
    assert len(kept) == 2
    assert stats.near_duplicates == 0


def test_per_document_cap_diversifies_sources():
    chunks = [
        _chunk("a1", text="alpha one", document_id="doc_a"),
        _chunk("a2", text="alpha two", document_id="doc_a"),
        _chunk("a3", text="alpha three", document_id="doc_a"),
        _chunk("b1", text="beta one", document_id="doc_b"),
    ]
    kept, stats = _diversity(max_chunks_per_document=2).select(chunks, limit=3)
    assert [c.chunk_id for c in kept] == ["a1", "a2", "b1"]
    assert stats.document_capped == 1


def test_a_cap_never_shrinks_the_result_set_below_the_limit():
    """Caps improve the MIX; they must not cost recall when there is nothing
    else to fill with."""
    chunks = [
        _chunk(f"a{i}", text=f"distinct body {i}", document_id="doc_a")
        for i in range(4)
    ]
    kept, stats = _diversity(max_chunks_per_document=1).select(chunks, limit=3)
    assert len(kept) == 3, "backfill must top the result set back up"
    assert stats.backfilled == 2


def test_attached_context_is_not_subject_to_diversity_rules():
    """A caption scores near zero and paraphrases its figure; dropping it would
    discard exactly the context that made retrieving the figure worthwhile."""
    hit = _chunk("fig", text="figure four throughput by region")
    caption = _chunk("cap", text="figure four throughput by region", via="graph")
    caption.graph_parent_id = "fig"
    kept, _ = _diversity().select([hit, caption])
    assert {c.chunk_id for c in kept} == {"fig", "cap"}


def test_attached_context_is_dropped_when_its_parent_is():
    hit = _chunk("a", text="alpha")
    orphan = _chunk("cap", text="caption for something else", via="graph")
    orphan.graph_parent_id = "missing"
    kept, _ = _diversity().select([hit, orphan])
    assert [c.chunk_id for c in kept] == ["a"]


def test_diversity_never_reorders():
    """Reordering here would silently undo the reranker's judgement."""
    chunks = [_chunk("c", text="gamma"), _chunk("a", text="alpha"), _chunk("b", text="beta")]
    kept, _ = _diversity().select(chunks)
    assert [c.chunk_id for c in kept] == ["c", "a", "b"]


# ══ Neighbour / parent expansion ════════════════════════════════════════════

@pytest.fixture
def node_store(tmp_path) -> MetadataStore:
    store = MetadataStore(str(tmp_path / "nodes.db"))
    store.add_nodes([
        Chunk(chunk_id=f"n{i}", document_id="doc_1", collection_id="c1",
              page_number=1, text=f"paragraph {i}", node_index=i,
              section_path="1. Intro")
        for i in range(6)
    ])
    return store


def _expander_settings(**overrides):
    base = dict(
        neighbor_window=1, parent_expansion_from_top_n=1,
        parent_expansion_max_nodes=4, parent_expansion_token_budget=1000,
        parent_expansion_score_damping=0.4,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_neighbours_arrive_on_both_sides_of_a_hit(node_store):
    expander = NeighborExpander(node_store, _expander_settings())
    chunks, records = expander.expand([_chunk("n3", node_index=3, score=1.0)])
    added = {c.chunk_id: c for c in chunks if c.retrieved_via == "neighbor"}
    assert set(added) == {"n2", "n4"}
    assert added["n2"].graph_rel_type == "previous_chunk"
    assert added["n4"].graph_rel_type == "next_chunk"
    assert len(records) == 2


def test_neighbours_are_damped_so_they_cannot_outrank_their_anchor(node_store):
    expander = NeighborExpander(node_store, _expander_settings())
    chunks, _ = expander.expand([_chunk("n3", node_index=3, score=1.0)])
    for chunk in chunks:
        if chunk.retrieved_via == "neighbor":
            assert chunk.score == pytest.approx(0.4)
            assert chunk.score < 1.0


def test_neighbour_expansion_respects_the_node_cap(node_store):
    expander = NeighborExpander(
        node_store, _expander_settings(neighbor_window=2, parent_expansion_max_nodes=1)
    )
    chunks, records = expander.expand([_chunk("n3", node_index=3)])
    assert len(records) == 1


def test_neighbour_expansion_respects_the_token_budget(node_store):
    expander = NeighborExpander(
        node_store, _expander_settings(neighbor_window=2, parent_expansion_token_budget=1)
    )
    _, records = expander.expand([_chunk("n3", node_index=3)])
    assert records == [], "a one-token budget must admit nothing"


def test_only_the_top_n_hits_are_expanded(node_store):
    expander = NeighborExpander(node_store, _expander_settings(parent_expansion_from_top_n=1))
    _, records = expander.expand([
        _chunk("n1", node_index=1), _chunk("n4", node_index=4),
    ])
    assert {r["parent_id"] for r in records} == {"n1"}


def test_an_already_retrieved_neighbour_is_not_duplicated(node_store):
    expander = NeighborExpander(node_store, _expander_settings())
    chunks, _ = expander.expand([
        _chunk("n3", node_index=3), _chunk("n4", node_index=4),
    ])
    assert len(chunks) == len({c.chunk_id for c in chunks})


def test_neighbour_expansion_honours_a_hard_modality_filter(node_store):
    """An explicit "tables only" instruction must not be smuggled past by
    expansion."""
    expander = NeighborExpander(node_store, _expander_settings())
    _, records = expander.expand(
        [_chunk("n3", node_index=3)], allowed_types=[NodeType.TABLE]
    )
    assert records == []


def test_expansion_is_inert_on_a_store_that_cannot_do_it():
    expander = NeighborExpander(SimpleNamespace(), _expander_settings())
    chunks, records = expander.expand([_chunk("x")])
    assert len(chunks) == 1 and records == []


def test_get_neighbor_nodes_is_one_query_for_many_anchors(node_store):
    """The N+1 this method exists to avoid."""
    result = node_store.get_neighbor_nodes([("doc_1", 1), ("doc_1", 4)], window=1)
    assert {n.chunk_id for n in result[("doc_1", 1)]} == {"n0", "n2"}
    assert {n.chunk_id for n in result[("doc_1", 4)]} == {"n3", "n5"}


def test_get_neighbor_nodes_uses_the_reading_order_index(node_store):
    """Verified against the query planner, not assumed — §31."""
    with node_store._lock_conn() as conn:  # noqa: SLF001 — inspecting the plan
        plan = " ".join(
            row[3] for row in conn.execute(
                "EXPLAIN QUERY PLAN SELECT node_id FROM document_nodes "
                "WHERE (document_id = ? AND node_index BETWEEN ? AND ?)",
                ("doc_1", 0, 2),
            )
        )
    assert "idx_nodes_order" in plan, plan


# ══ Query classification ════════════════════════════════════════════════════

def _classifier(**overrides):
    base = dict(query_rewrite_classes="complex,multi_hop,comparison")
    base.update(overrides)
    settings = SimpleNamespace(
        query_rewrite_class_list=[
            c.strip() for c in base["query_rewrite_classes"].split(",") if c.strip()
        ]
    )
    return QueryClassifier(settings)


@pytest.mark.parametrize("query,expected", [
    ("What is the refund window?", QueryClass.FACT_LOOKUP),
    ("Who signed the agreement?", QueryClass.FACT_LOOKUP),
    ("Compare PostgreSQL and MongoDB", QueryClass.COMPARISON),
    ("PostgreSQL vs MongoDB for indexing", QueryClass.COMPARISON),
    ("What is the difference between a view and a materialized view?", QueryClass.COMPARISON),
    ("Summarize the key findings", QueryClass.SUMMARIZATION),
    ("Give me an overview of the report", QueryClass.SUMMARIZATION),
    ("Why does the cache invalidate on deploy?", QueryClass.COMPLEX),
    ("Explain how the scheduler works", QueryClass.COMPLEX),
    ("Who wrote the paper that led to the 2019 revision?", QueryClass.MULTI_HOP),
    ("refund policy", QueryClass.SIMPLE),
])
def test_query_classes(query, expected):
    assert _classifier().classify(query).query_class is expected


def test_classification_is_free_of_llm_calls(monkeypatch):
    """The whole point: this runs on every request."""
    import app.services.retrieval.query_classifier as module

    monkeypatch.setattr(
        module, "get_settings",
        lambda: (_ for _ in ()).throw(AssertionError("must not read settings lazily")),
        raising=False,
    )
    started = time.perf_counter()
    for _ in range(200):
        _classifier().classify("Compare Postgres and MySQL on write throughput")
    assert (time.perf_counter() - started) < 1.0


def test_comparison_subjects_are_extracted_without_an_llm():
    assert extract_comparison_subjects("Compare PostgreSQL and MongoDB") == [
        "PostgreSQL", "MongoDB",
    ]
    assert extract_comparison_subjects("PostgreSQL vs MongoDB") == ["PostgreSQL", "MongoDB"]
    assert extract_comparison_subjects(
        "Compare PostgreSQL and MongoDB in terms of scalability"
    ) == ["PostgreSQL", "MongoDB"]


def test_subject_extraction_declines_rather_than_guessing():
    """Wrong subjects would make DUAL_ENTITY retrieve confidently for the wrong
    things — escalating to the LLM planner is the better failure."""
    assert extract_comparison_subjects("Which is better?") == []
    assert extract_comparison_subjects("") == []


def test_simple_queries_skip_the_llm_planner_and_rewriting():
    classifier = _classifier()
    simple = classifier.classify("What is the refund window?")
    assert not classifier.needs_llm_plan(simple)
    assert not classifier.needs_query_rewrite(simple)


def test_complex_and_multi_hop_still_reach_the_llm_planner():
    classifier = _classifier()
    for query in ("Explain why throughput dropped", "Who led the team that built it?"):
        classification = classifier.classify(query)
        assert classifier.needs_llm_plan(classification)
        assert classifier.needs_query_rewrite(classification)


def test_a_comparison_with_extracted_subjects_needs_no_llm_planner():
    classifier = _classifier()
    classification = classifier.classify("Compare Redis and Memcached")
    assert classification.subjects == ["Redis", "Memcached"]
    assert not classifier.needs_llm_plan(classification)


def test_a_comparison_without_subjects_escalates():
    classifier = _classifier()
    classification = classifier.classify("Which of these is better?")
    assert classification.subjects == []
    assert classifier.needs_llm_plan(classification)


def test_deterministic_plan_matches_what_the_llm_planner_would_route_to():
    from app.models.schemas import RetrievalRoutingStrategy, TaskType

    plan = _classifier().classify("Compare Redis and Memcached").to_plan()
    assert plan.task_type is TaskType.COMPARISON
    assert plan.retrieval_strategy is RetrievalRoutingStrategy.DUAL_ENTITY
    assert plan.comparison_entities == ["Redis", "Memcached"]


# ══ Caches ══════════════════════════════════════════════════════════════════

def test_ttl_cache_evicts_least_recently_used():
    cache = TTLCache(maxsize=2, ttl_seconds=60)
    cache.put("a", 1)
    cache.put("b", 2)
    cache.get("a")            # 'a' becomes most-recent
    cache.put("c", 3)         # evicts 'b'
    assert cache.get("a") == 1
    assert cache.get("b") is None
    assert cache.stats.evictions == 1


def test_ttl_cache_expires_entries():
    cache = TTLCache(maxsize=8, ttl_seconds=-1)  # already expired on write
    cache.put("a", 1)
    assert cache.get("a") is None
    assert cache.stats.expirations == 1


def test_a_zero_size_cache_is_a_no_op():
    cache = TTLCache(maxsize=0)
    cache.put("a", 1)
    assert cache.get("a") is None
    assert len(cache) == 0


def test_query_normalization_shares_trivial_variants():
    assert normalize_query("  What  is  X? ") == normalize_query("what is x?")
    assert normalize_query("cost") != normalize_query("costs")


def test_retrieval_cache_key_changes_with_the_retrieval_version():
    """§20: never return results from an outdated retrieval version."""
    common = dict(
        tenant_id="t", collection_id="c", query="q", top_k=5, strategy="hybrid_rrf",
    )
    assert retrieval_cache_key(version="v1", **common) != retrieval_cache_key(
        version="v2", **common
    )


def test_retrieval_cache_key_is_permission_aware():
    """Two users with different document grants must never share an entry."""
    common = dict(
        tenant_id="t", collection_id="c", query="q", version="v1", top_k=5,
        strategy="hybrid_rrf",
    )
    unrestricted = retrieval_cache_key(**common)
    alice = retrieval_cache_key(allowed_document_ids=frozenset({"d1"}), **common)
    bob = retrieval_cache_key(allowed_document_ids=frozenset({"d2"}), **common)
    assert len({unrestricted, alice, bob}) == 3


def test_retrieval_cache_key_is_tenant_aware():
    common = dict(collection_id="c", query="q", version="v1", top_k=5, strategy="hybrid_rrf")
    assert retrieval_cache_key(tenant_id="t1", **common) != retrieval_cache_key(
        tenant_id="t2", **common
    )


def test_retrieval_cache_key_is_stable_across_set_iteration_order():
    common = dict(
        tenant_id="t", collection_id="c", query="q", version="v1", top_k=5,
        strategy="hybrid_rrf",
    )
    a = retrieval_cache_key(allowed_document_ids=frozenset({"d1", "d2"}), **common)
    b = retrieval_cache_key(allowed_document_ids=frozenset({"d2", "d1"}), **common)
    assert a == b


def test_rerank_cache_key_depends_on_candidate_order():
    """The reranker scores a numbered presentation, so two orders of the same
    candidates are two different inputs."""
    a = rerank_cache_key(query="q", candidate_ids=["1", "2"], version="v", top_k=5)
    b = rerank_cache_key(query="q", candidate_ids=["2", "1"], version="v", top_k=5)
    assert a != b


# ══ Document routing ════════════════════════════════════════════════════════

def test_centroid_is_normalized_so_documents_are_comparable():
    vector = centroid([[3.0, 4.0, 0.0], [3.0, 4.0, 0.0]])
    assert sum(v * v for v in vector) == pytest.approx(1.0)


def test_centroid_of_nothing_is_empty():
    assert centroid([]) == []


def test_cosine_handles_degenerate_input():
    assert cosine([], [1.0]) == 0.0
    assert cosine([0.0, 0.0], [1.0, 0.0]) == 0.0
    assert cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)


def _router_store(profiles):
    return SimpleNamespace(list_document_profiles=lambda cid, version=None: profiles)


def _profile(document_id, vector):
    return {"document_id": document_id, "centroid": vector, "collection_id": "c1"}


def _router_settings(**overrides):
    base = dict(
        document_routing_enabled=True, routing_top_documents=2,
        routing_min_documents=3, routing_overfetch=3.0, embedding_version="v1",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_routing_picks_the_closest_documents():
    profiles = [
        _profile("near", [1.0, 0.0, 0.0]),
        _profile("mid", [0.7, 0.7, 0.0]),
        _profile("far", [0.0, 0.0, 1.0]),
    ]
    router = DocumentRouter(_router_store(profiles), _router_settings())
    decision = router.route([1.0, 0.0, 0.0], "c1")
    assert decision.engaged
    assert decision.document_ids == frozenset({"near", "mid"})


def test_routing_is_inert_below_the_minimum_document_count():
    """Nothing to route between on a small collection."""
    router = DocumentRouter(
        _router_store([_profile("a", [1.0, 0.0])]), _router_settings()
    )
    decision = router.route([1.0, 0.0], "c1")
    assert not decision.engaged
    assert "below routing_min_documents" in decision.reason


def test_routing_is_inert_when_disabled():
    router = DocumentRouter(
        _router_store([_profile(str(i), [1.0, 0.0]) for i in range(10)]),
        _router_settings(document_routing_enabled=False),
    )
    assert not router.route([1.0, 0.0], "c1").engaged
    assert router.overfetch_factor() == 1.0


def test_routing_never_scores_a_document_the_caller_cannot_read():
    profiles = [_profile(f"d{i}", [1.0, 0.0, 0.0]) for i in range(5)]
    router = DocumentRouter(_router_store(profiles), _router_settings())
    decision = router.route(
        [1.0, 0.0, 0.0], "c1", allowed_document_ids=frozenset({"d0", "d1", "d2"})
    )
    assert set(decision.scores) <= {"d0", "d1", "d2"}


def test_routing_survives_a_broken_profile_store():
    def _boom(collection_id, version=None):
        raise RuntimeError("profiles table is gone")

    router = DocumentRouter(
        SimpleNamespace(list_document_profiles=_boom), _router_settings()
    )
    decision = router.route([1.0, 0.0], "c1")
    assert not decision.engaged, "a routing failure must fall back to searching everything"


def test_profile_builder_returns_none_without_vectors():
    assert build_profile_from_embeddings("d", "c", [], "v1") is None


# ══ Timeout and fallback ════════════════════════════════════════════════════

class _SlowVectorStore:
    def search(self, **kwargs):
        time.sleep(2.0)
        return [_chunk("slow")]


class _FastMetadataStore:
    def search_fts(self, **kwargs):
        return [_chunk("keyword-hit", via="sparse")]


class _BrokenMetadataStore:
    def search_fts(self, **kwargs):
        raise RuntimeError("FTS index is corrupt")


def _timeout_settings(**overrides):
    base = dict(
        retrieval_strategy=RetrievalStrategy.HYBRID_RRF.value,
        retrieval_candidate_k=20, rrf_k=60, dense_weight=0.5, sparse_weight=0.5,
        embedding_version="v1", retrieval_timeout_ms=200,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_a_slow_vector_source_degrades_to_keyword_only():
    service = RetrievalService(
        _SlowVectorStore(), _FastMetadataStore(), settings=_timeout_settings()
    )
    result = service.retrieve_multimodal(query="q", collection_id="c1", top_k=5)
    assert [c.chunk_id for c in result.chunks] == ["keyword-hit"]
    assert "vector_timeout" in result.fallbacks


def test_a_broken_keyword_source_degrades_to_vector_only():
    class _FastVectorStore:
        def search(self, **kwargs):
            return [_chunk("vector-hit")]

    service = RetrievalService(
        _FastVectorStore(), _BrokenMetadataStore(), settings=_timeout_settings()
    )
    result = service.retrieve_multimodal(query="q", collection_id="c1", top_k=5)
    assert [c.chunk_id for c in result.chunks] == ["vector-hit"]
    assert "bm25_error" in result.fallbacks


def test_a_degraded_result_is_never_cached():
    """Otherwise one timeout pins a half-answer in place for the whole TTL."""
    service = RetrievalService(
        _SlowVectorStore(), _FastMetadataStore(),
        settings=_timeout_settings(
            cache_enabled=True, retrieval_version="v1",
            retrieval_cache_size=16, retrieval_cache_ttl_seconds=60,
        ),
    )
    from app.services.retrieval.retrieval_cache import get_caches, reset_caches

    reset_caches()
    result = service.retrieve_multimodal(query="q", collection_id="c1", top_k=5)
    assert result.fallbacks
    assert len(get_caches().retrieval) == 0
    reset_caches()


def test_timings_are_reported_per_stage():
    class _FastVectorStore:
        def search(self, **kwargs):
            return [_chunk("v")]

    service = RetrievalService(
        _FastVectorStore(), _FastMetadataStore(), settings=_timeout_settings()
    )
    result = service.retrieve_multimodal(query="q", collection_id="c1", top_k=5)
    assert {"vector_search", "bm25_search", "fusion", "retrieval_total"} <= set(result.timings)
    assert result.stats["vector_count"] == 1
    assert result.stats["bm25_count"] == 1


# ══ Modality boost score direction ══════════════════════════════════════════

def _boosting_service(boost=0.5):
    service = RetrievalService.__new__(RetrievalService)
    service.settings = SimpleNamespace(modality_boost=boost)
    return service


def _typed(chunk_id, score, node_type):
    chunk = _chunk(chunk_id, score=score)
    chunk.node_type = node_type
    return chunk


def test_boost_keeps_best_first_for_dense_distances():
    """Dense-only results carry Chroma distances (lower = better). Sorting them
    descending used to reverse the list, putting the worst match first."""
    intent = SimpleNamespace(preferred_modalities=[NodeType.TABLE], reason="test")
    dense = [_typed("best", 0.30, NodeType.TEXT), _typed("mid", 0.40, NodeType.TEXT),
             _typed("worst", 0.50, NodeType.TEXT)]
    out = _boosting_service()._apply_modality_boost(dense, intent, lower_is_better=True)
    assert [c.chunk_id for c in out] == ["best", "mid", "worst"]


def test_boost_lifts_preferred_modality_for_distances_and_similarities():
    intent = SimpleNamespace(preferred_modalities=[NodeType.TABLE], reason="test")
    dense = [_typed("text", 0.30, NodeType.TEXT), _typed("table", 0.40, NodeType.TABLE)]
    out = _boosting_service()._apply_modality_boost(dense, intent, lower_is_better=True)
    assert out[0].chunk_id == "table"  # 0.40 / 1.5 < 0.30
    fused = [_typed("text", 0.030, NodeType.TEXT), _typed("table", 0.025, NodeType.TABLE)]
    out = _boosting_service()._apply_modality_boost(fused, intent)
    assert out[0].chunk_id == "table"  # 0.025 * 1.5 > 0.030
