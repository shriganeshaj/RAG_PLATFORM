"""
Tests for phase 2 of the knowledge-graph layer: semantic cross-document
entity dedup — the second (embedding-based) tier of resolution that catches
"Acme Corp" vs "Acme Corporation" after phase 1's exact-name match misses.

Two independent signals, not one combined embedding: live-measured against
BGE-M3, a single "type: name — context" vector doesn't separate true merges
from false merges (topic similarity in the context dominates over name
identity). NAME similarity gates candidacy; CONTEXT similarity is then a
floor that must also clear, to catch the rare same-literal-name-different-
real-entity case (two different people both named "John Smith").
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.services.ingestion.entity_service as entity_mod
from app.db.metadata_store import MetadataStore
from app.db.vector_store import ChromaVectorStore
from app.services.ingestion.entity_service import (
    _RawEntity,
    _context_text,
    _name_text,
    _resolve_entities,
    extract_entities_for_document,
)


def _settings(name_threshold=0.85, context_floor=0.65, context_chars=200):
    return SimpleNamespace(
        entity_extract_batch_chars=8000, entity_extract_concurrency=1,
        entity_extract_max_tokens=1200,
        entity_extract_type_list=["person", "org", "location", "date", "product", "event", "metric", "other"],
        entity_merge_name_similarity_threshold=name_threshold,
        entity_merge_context_similarity_floor=context_floor,
        entity_merge_context_chars=context_chars,
    )


# ─── entity_service text builders ───────────────────────────────────────────

def test_name_text_is_type_and_name_only():
    raw = _RawEntity(name="Acme Corp", entity_type="org", passage=1, context="unrelated context here")
    text = _name_text(raw)
    assert text == "org: Acme Corp"
    assert "unrelated" not in text


def test_context_text_includes_truncated_context():
    raw = _RawEntity(name="Acme Corp", entity_type="org", passage=1, context="x" * 500)
    text = _context_text(raw, _settings(context_chars=50))
    assert text.startswith("org: Acme Corp — ")
    assert len(text) < 100  # context truncated to 50 chars, not the full 500


# ─── ChromaVectorStore entity index (real, ephemeral, tmp_path) ────────────

def test_entity_embedding_roundtrip_and_similarity(tmp_path):
    vs = ChromaVectorStore(str(tmp_path / "chroma"))
    vs.add_entity_embedding("ent_a", "col_1", "org", "org: Acme Corp", [1.0, 0.0], "org: Acme Corp — ctx", [1.0, 0.0])

    identical = vs.search_entity_names([1.0, 0.0], "col_1", "org", top_k=1)
    assert identical[0][0] == "ent_a"
    assert identical[0][1] == pytest.approx(1.0, abs=1e-4)

    orthogonal = vs.search_entity_names([0.0, 1.0], "col_1", "org", top_k=1)
    assert orthogonal[0][1] == pytest.approx(0.0, abs=1e-4)


def test_get_entity_context_embedding_roundtrip(tmp_path):
    vs = ChromaVectorStore(str(tmp_path / "chroma"))
    vs.add_entity_embedding("ent_a", "col_1", "org", "org: Acme", [1.0, 0.0], "org: Acme — ctx", [0.6, 0.8])

    ctx = vs.get_entity_context_embedding("ent_a")
    assert ctx is not None and len(ctx) == 2

    assert vs.get_entity_context_embedding("ent_does_not_exist") is None


def test_search_entity_names_filters_by_collection(tmp_path):
    vs = ChromaVectorStore(str(tmp_path / "chroma"))
    vs.add_entity_embedding("ent_a", "col_1", "org", "org: Acme", [1.0, 0.0], "org: Acme — c", [1.0, 0.0])
    assert vs.search_entity_names([1.0, 0.0], "col_2", "org", top_k=5) == []


def test_search_entity_names_filters_by_type(tmp_path):
    vs = ChromaVectorStore(str(tmp_path / "chroma"))
    vs.add_entity_embedding("ent_a", "col_1", "org", "org: Acme", [1.0, 0.0], "org: Acme — c", [1.0, 0.0])
    assert vs.search_entity_names([1.0, 0.0], "col_1", "person", top_k=5) == []


def test_search_entity_names_empty_embedding_returns_empty(tmp_path):
    vs = ChromaVectorStore(str(tmp_path / "chroma"))
    assert vs.search_entity_names([], "col_1", "org") == []


def test_delete_entity_embeddings_for_collection_removes_both_signals(tmp_path):
    vs = ChromaVectorStore(str(tmp_path / "chroma"))
    vs.add_entity_embedding("ent_a", "col_1", "org", "org: Acme", [1.0, 0.0], "org: Acme — c", [1.0, 0.0])
    vs.add_entity_embedding("ent_b", "col_2", "org", "org: Other", [0.0, 1.0], "org: Other — c", [0.0, 1.0])

    vs.delete_entity_embeddings_for_collection("col_1")

    assert vs.search_entity_names([1.0, 0.0], "col_1", "org", top_k=5) == []
    assert vs.get_entity_context_embedding("ent_a") is None
    # col_2's entity is untouched.
    assert len(vs.search_entity_names([0.0, 1.0], "col_2", "org", top_k=5)) == 1
    assert vs.get_entity_context_embedding("ent_b") is not None


# ─── entity_service._resolve_entities ──────────────────────────────────────

def test_resolve_entities_tier1_exact_match_never_calls_embeddings(tmp_path, monkeypatch):
    store = MetadataStore(str(tmp_path / "meta.db"))
    existing, _ = store.get_or_create_entity("col_1", "Acme Corp", "org")

    def boom(texts):
        raise AssertionError("Tier 1 exact match should never reach the embedding endpoint")
    monkeypatch.setattr(entity_mod, "embed_texts", boom)

    raw = [_RawEntity(name="acme corp", entity_type="org", passage=1, context="")]  # different case
    resolved = _resolve_entities(raw, "col_1", store, vector_store=object(), settings=_settings())

    assert resolved[0].entity_id == existing.entity_id


def _fake_embed_acme_clusters(texts):
    """Anything mentioning 'acme' clusters tightly; anything else lands on
    an orthogonal vector — used for both name_texts and context_texts since
    both are derived from the same raw entity name in these tests."""
    return [[1.0, 0.01] if "acme" in t.lower() else [0.0, 1.0] for t in texts]


def test_resolve_entities_tier2_merges_when_name_and_context_both_pass(tmp_path, monkeypatch):
    store = MetadataStore(str(tmp_path / "meta.db"))
    vs = ChromaVectorStore(str(tmp_path / "chroma"))
    existing, _ = store.get_or_create_entity("col_1", "Acme Corporation", "org")
    vs.add_entity_embedding(
        existing.entity_id, "col_1", "org",
        "org: Acme Corporation", [1.0, 0.0],
        "org: Acme Corporation — announced results", [1.0, 0.0],
    )

    monkeypatch.setattr(entity_mod, "embed_texts", _fake_embed_acme_clusters)

    raw = [_RawEntity(name="Acme Corp", entity_type="org", passage=1, context="announced results")]
    resolved = _resolve_entities(raw, "col_1", store, vs, _settings())

    assert resolved[0].entity_id == existing.entity_id  # merged, no new entity created
    assert len(store.list_entities("col_1")) == 1


def test_resolve_entities_tier2_below_name_threshold_creates_new_entity_and_indexes_it(tmp_path, monkeypatch):
    store = MetadataStore(str(tmp_path / "meta.db"))
    vs = ChromaVectorStore(str(tmp_path / "chroma"))
    existing, _ = store.get_or_create_entity("col_1", "Acme Corporation", "org")
    vs.add_entity_embedding(
        existing.entity_id, "col_1", "org",
        "org: Acme Corporation", [1.0, 0.0], "org: Acme Corporation — c", [1.0, 0.0],
    )

    # A genuinely different name -> orthogonal name embedding -> name_sim
    # ~0.0, well below threshold. Must NOT merge regardless of context.
    monkeypatch.setattr(entity_mod, "embed_texts", _fake_embed_acme_clusters)

    raw = [_RawEntity(name="Widgets Inc", entity_type="org", passage=1, context="a different company")]
    resolved = _resolve_entities(raw, "col_1", store, vs, _settings())

    assert resolved[0].entity_id != existing.entity_id
    assert len(store.list_entities("col_1")) == 2
    # The new entity's NAME embedding was indexed, so a FUTURE near-duplicate
    # of IT would also be found.
    hits = vs.search_entity_names([0.0, 1.0], "col_1", "org", top_k=5)
    assert resolved[0].entity_id in [h[0] for h in hits]


def test_resolve_entities_high_name_similarity_but_low_context_similarity_does_not_merge(tmp_path, monkeypatch):
    """The scenario that motivated splitting the signal in the first place:
    two DIFFERENT real-world entities that happen to share a (near-)identical
    name must not merge just because the name matches — context divergence
    should reject it. Uses a near-identical, not byte-identical, name so
    Tier 1's exact match misses and Tier 2 is what's actually exercised."""
    store = MetadataStore(str(tmp_path / "meta.db"))
    vs = ChromaVectorStore(str(tmp_path / "chroma"))
    existing, _ = store.get_or_create_entity("col_1", "John Smith", "person")
    vs.add_entity_embedding(
        existing.entity_id, "col_1", "person",
        "person: John Smith", [1.0, 0.0],
        "person: John Smith — CEO of Acme Corp, announced the merger", [1.0, 0.0],
    )

    def fake_embed(texts):
        # Name texts (no " — ") both mention "smith" -> near-perfect name match.
        # Context texts (contain " — ") point in an ORTHOGONAL direction ->
        # low context similarity, simulating a very different topic/person.
        return [
            [1.0, 0.0] if "smith" in t.lower() and " — " not in t else [0.0, 1.0]
            for t in texts
        ]
    monkeypatch.setattr(entity_mod, "embed_texts", fake_embed)

    # "John A. Smith" -- Tier 1's normalized-key match misses ("john a. smith"
    # != "john smith"), so this genuinely exercises Tier 2.
    raw = [_RawEntity(name="John A. Smith", entity_type="person", passage=1, context="a local plumber fixed the leak")]
    resolved = _resolve_entities(raw, "col_1", store, vs, _settings())

    assert resolved[0].entity_id != existing.entity_id  # correctly rejected despite near-identical name
    assert len(store.list_entities("col_1")) == 2


def test_resolve_entities_embedding_failure_falls_back_to_creating(tmp_path, monkeypatch):
    store = MetadataStore(str(tmp_path / "meta.db"))
    vs = ChromaVectorStore(str(tmp_path / "chroma"))

    def boom(texts):
        raise RuntimeError("embedding endpoint unreachable")
    monkeypatch.setattr(entity_mod, "embed_texts", boom)

    raw = [_RawEntity(name="Acme Corp", entity_type="org", passage=1, context="")]
    resolved = _resolve_entities(raw, "col_1", store, vs, _settings())  # must not raise

    assert resolved[0].canonical_name == "Acme Corp"
    assert len(store.list_entities("col_1")) == 1


def test_resolve_entities_without_vector_store_skips_tier2(tmp_path, monkeypatch):
    """vector_store=None (phase 1 behavior, or a caller that opts out) must
    resolve via Tier 1 only and never touch the embedding endpoint for a
    genuinely new name."""
    store = MetadataStore(str(tmp_path / "meta.db"))

    def boom(texts):
        raise AssertionError("must not call embed_texts when vector_store is None")
    monkeypatch.setattr(entity_mod, "embed_texts", boom)

    raw = [_RawEntity(name="Brand New Co", entity_type="org", passage=1, context="")]
    resolved = _resolve_entities(raw, "col_1", store, vector_store=None, settings=_settings())

    assert resolved[0].canonical_name == "Brand New Co"


# ─── End-to-end: same entity, different documents, different wording ──────

def test_extract_entities_merges_same_entity_across_documents(tmp_path, monkeypatch):
    """The actual 'Acme Corp vs Acme Corporation' scenario: two SEPARATE
    ingestion runs (different documents, same collection) naming the same
    real-world org differently must resolve to ONE entity, not two."""
    store = MetadataStore(str(tmp_path / "meta.db"))
    vs = ChromaVectorStore(str(tmp_path / "chroma"))

    monkeypatch.setattr(entity_mod, "embed_texts", _fake_embed_acme_clusters)

    def fake_chat_doc1(**kwargs):
        return '{"entities": [{"name": "Acme Corp", "type": "org", "passage": 1, "context": "Acme Corp Q3 results"}], "relations": []}'
    def fake_chat_doc2(**kwargs):
        return '{"entities": [{"name": "Acme Corporation", "type": "org", "passage": 1, "context": "Acme Corporation announced"}], "relations": []}'

    chunk1 = entity_mod.Chunk(chunk_id="n1", document_id="doc_1", collection_id="col_1",
                               page_number=1, text="Acme Corp reported Q3 results.")
    chunk2 = entity_mod.Chunk(chunk_id="n2", document_id="doc_2", collection_id="col_1",
                               page_number=1, text="Acme Corporation announced new products.")

    monkeypatch.setattr(entity_mod, "chat_completion", fake_chat_doc1)
    extract_entities_for_document(
        [(None, [chunk1])], "doc_1", "col_1", store, _settings(), vector_store=vs,
    )

    monkeypatch.setattr(entity_mod, "chat_completion", fake_chat_doc2)
    extract_entities_for_document(
        [(None, [chunk2])], "doc_2", "col_1", store, _settings(), vector_store=vs,
    )

    entities = store.list_entities("col_1")
    assert len(entities) == 1  # merged into a single entity, not two
    assert entities[0].document_count == 2  # mentioned by both documents
    assert entities[0].mention_count == 2
