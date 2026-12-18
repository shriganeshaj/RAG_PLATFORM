"""
Tests for phase 4 of the knowledge-graph layer: retrieval-time entity
expansion — pulling in other chunks that mention the same corroborated
entity as a top hit, the semantic counterpart to structural graph expansion.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.db.metadata_store import MetadataStore
from app.models.schemas import Chunk, Document, DocumentStatus, NodeType, RetrievedChunk
from app.services.retrieval.entity_expansion import EntityExpander
from app.services.retrieval.retrieval_service import RetrievalService


# ─── MetadataStore.expand_via_entities ─────────────────────────────────────

def _node(store, node_id, document_id, text="text", collection_id="col_1"):
    store.create_document(Document(id=document_id, collection_id=collection_id, filename="f.pdf", status=DocumentStatus.READY)) \
        if store.get_document(document_id) is None else None
    store.add_nodes([Chunk(chunk_id=node_id, document_id=document_id, collection_id=collection_id, page_number=1, text=text)])


def test_expand_via_entities_finds_corroborated_cross_document_mentions(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    _node(store, "seed", "doc_1")
    _node(store, "other_doc2", "doc_2")

    acme, _ = store.get_or_create_entity("col_1", "Acme Corp", "org")
    store.add_entity_mentions([
        (acme.entity_id, "seed", "doc_1", "col_1", "Acme Corp", ""),
        (acme.entity_id, "other_doc2", "doc_2", "col_1", "Acme Corp", ""),
    ])

    expanded = store.expand_via_entities(["seed"], min_mention_count=2, limit=10)

    assert len(expanded) == 1
    node, entity_name, source_id = expanded[0]
    assert node.chunk_id == "other_doc2"
    assert entity_name == "Acme Corp"
    assert source_id == "seed"


def test_expand_via_entities_excludes_seeds_and_existing(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    _node(store, "seed", "doc_1")
    _node(store, "other", "doc_2")
    acme, _ = store.get_or_create_entity("col_1", "Acme", "org")
    store.add_entity_mentions([
        (acme.entity_id, "seed", "doc_1", "col_1", "Acme", ""),
        (acme.entity_id, "other", "doc_2", "col_1", "Acme", ""),
    ])

    assert store.expand_via_entities(["seed"], min_mention_count=1, exclude_ids={"other"}) == []


def test_expand_via_entities_respects_min_mention_count(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    _node(store, "seed", "doc_1")
    _node(store, "other", "doc_2")
    rare, _ = store.get_or_create_entity("col_1", "Rare Co", "org")
    store.add_entity_mentions([
        (rare.entity_id, "seed", "doc_1", "col_1", "Rare Co", ""),
        (rare.entity_id, "other", "doc_2", "col_1", "Rare Co", ""),
    ])

    # Mentioned only twice; threshold of 3 excludes it entirely.
    assert store.expand_via_entities(["seed"], min_mention_count=3) == []
    assert len(store.expand_via_entities(["seed"], min_mention_count=2)) == 1


def test_expand_via_entities_empty_seeds_returns_empty(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    assert store.expand_via_entities([]) == []


def test_expand_via_entities_respects_limit(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    _node(store, "seed", "doc_1")
    acme, _ = store.get_or_create_entity("col_1", "Acme", "org")
    mentions = [(acme.entity_id, "seed", "doc_1", "col_1", "Acme", "")]
    for i in range(5):
        node_id = f"other_{i}"
        _node(store, node_id, f"doc_{i+2}")
        mentions.append((acme.entity_id, node_id, f"doc_{i+2}", "col_1", "Acme", ""))
    store.add_entity_mentions(mentions)

    assert len(store.expand_via_entities(["seed"], min_mention_count=1, limit=3)) == 3


# ─── EntityExpander ─────────────────────────────────────────────────────────

def _hit(cid, score=1.0):
    return RetrievedChunk(
        chunk_id=cid, document_id="doc_1", collection_id="col_1", page_number=1,
        text="hit text", node_type=NodeType.TEXT, score=score, retrieved_via="dense",
    )


class _FakeStore:
    def __init__(self, expanded):
        self._expanded = expanded
        self.calls = []

    def expand_via_entities(self, node_ids, min_mention_count, limit, exclude_ids):
        self.calls.append((list(node_ids), min_mention_count, limit))
        return self._expanded


def _settings(**overrides):
    base = dict(
        entity_expansion_enabled=True, entity_expansion_max_nodes=3,
        entity_expansion_score_damping=0.4, entity_expansion_min_mention_count=2,
        graph_expansion_from_top_n=3,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_entity_expander_adds_damped_scored_nodes():
    linked_node = Chunk(chunk_id="linked", document_id="doc_2", collection_id="col_1",
                         page_number=1, text="related text")
    store = _FakeStore(expanded=[(linked_node, "Acme Corp", "hit_1")])
    expander = EntityExpander(store, _settings())

    results, trace = expander.expand([_hit("hit_1", score=0.8)])

    assert len(results) == 2
    added = results[1]
    assert added.chunk_id == "linked"
    assert added.retrieved_via == "entity"
    assert added.graph_parent_id == "hit_1"
    assert added.graph_rel_type == "entity:Acme Corp"
    assert added.score == pytest.approx(0.8 * 0.4)
    assert len(trace) == 1 and trace[0]["entity"] == "Acme Corp"


def test_entity_expander_no_matches_returns_unchanged():
    store = _FakeStore(expanded=[])
    expander = EntityExpander(store, _settings())
    results, trace = expander.expand([_hit("hit_1")])
    assert len(results) == 1 and results[0].chunk_id == "hit_1"
    assert trace == []


def test_entity_expander_zero_budget_skips_entirely():
    store = _FakeStore(expanded=[(Chunk(chunk_id="x", document_id="d", collection_id="col_1", page_number=1, text="t"), "E", "hit_1")])
    expander = EntityExpander(store, _settings(entity_expansion_max_nodes=0))
    results, trace = expander.expand([_hit("hit_1")])
    assert len(results) == 1 and trace == []
    assert store.calls == []  # never even queried


def test_entity_expander_degrades_without_expand_via_entities_method():
    """A metadata store that doesn't implement the entity graph (an older or
    substituted store) must degrade to plain search, not crash."""
    class _BareStore:
        pass
    expander = EntityExpander(_BareStore(), _settings())
    results, trace = expander.expand([_hit("hit_1")])
    assert len(results) == 1 and trace == []


def test_entity_expander_passes_min_mention_count_through():
    store = _FakeStore(expanded=[])
    expander = EntityExpander(store, _settings(entity_expansion_min_mention_count=5))
    expander.expand([_hit("hit_1")])
    assert store.calls[0][1] == 5  # min_mention_count forwarded correctly


# ─── RetrievalService integration: end-to-end wiring ───────────────────────

class _RetrievalFakeMetadataStore:
    """Sparse search + an entity graph, wired together so a RetrievalService
    end-to-end call actually exercises entity expansion."""

    def __init__(self, sparse_results, expanded):
        self._sparse = sparse_results
        self._expanded = expanded
        self.expand_calls = []

    def search_fts(self, query, collection_id, document_id=None, top_k=10):
        return list(self._sparse[:top_k])

    def expand_via_entities(self, node_ids, min_mention_count, limit, exclude_ids):
        self.expand_calls.append(node_ids)
        return self._expanded


class _EmptyVectorStore:
    def search(self, **kwargs):
        return []


def test_retrieval_service_applies_entity_expansion_when_enabled(monkeypatch):
    monkeypatch.setattr(
        "app.services.retrieval.retrieval_service.embed_text", lambda text: [0.0, 1.0, 0.0],
    )
    hit = RetrievedChunk(chunk_id="hit_1", document_id="doc_1", collection_id="col_1",
                          page_number=1, text="hit", node_type=NodeType.TEXT, score=1.0)
    linked = Chunk(chunk_id="linked", document_id="doc_2", collection_id="col_1",
                   page_number=1, text="related")
    store = _RetrievalFakeMetadataStore(sparse_results=[hit], expanded=[(linked, "Acme", "hit_1")])
    settings = SimpleNamespace(
        retrieval_strategy="sparse", retrieval_candidate_k=20, rrf_k=60,
        dense_weight=0.5, sparse_weight=0.5, embedding_version="test@3",
        entity_expansion_enabled=True, entity_expansion_max_nodes=3,
        entity_expansion_score_damping=0.4, entity_expansion_min_mention_count=1,
        graph_expansion_from_top_n=3,
    )
    svc = RetrievalService(_EmptyVectorStore(), store, settings=settings)

    result = svc.retrieve_multimodal(query="q", collection_id="col_1", top_k=5)

    assert store.expand_calls == [["hit_1"]]
    ids = [c.chunk_id for c in result.chunks]
    assert ids == ["hit_1", "linked"]
    assert result.chunks[1].retrieved_via == "entity"


def test_retrieval_service_skips_entity_expansion_when_disabled(monkeypatch):
    monkeypatch.setattr(
        "app.services.retrieval.retrieval_service.embed_text", lambda text: [0.0, 1.0, 0.0],
    )
    hit = RetrievedChunk(chunk_id="hit_1", document_id="doc_1", collection_id="col_1",
                          page_number=1, text="hit", node_type=NodeType.TEXT, score=1.0)
    store = _RetrievalFakeMetadataStore(sparse_results=[hit], expanded=[
        (Chunk(chunk_id="linked", document_id="doc_2", collection_id="col_1", page_number=1, text="x"), "Acme", "hit_1"),
    ])
    settings = SimpleNamespace(
        retrieval_strategy="sparse", retrieval_candidate_k=20, rrf_k=60,
        dense_weight=0.5, sparse_weight=0.5, embedding_version="test@3",
        entity_expansion_enabled=False,
    )
    svc = RetrievalService(_EmptyVectorStore(), store, settings=settings)

    result = svc.retrieve_multimodal(query="q", collection_id="col_1", top_k=5)

    assert store.expand_calls == []
    assert [c.chunk_id for c in result.chunks] == ["hit_1"]
