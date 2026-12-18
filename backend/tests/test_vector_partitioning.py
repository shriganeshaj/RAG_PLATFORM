"""Tests for per-knowledge-base vector index partitioning.

Partitioning is simultaneously a latency fix and an isolation boundary, so the
tests cover both: that the hot query path issues no metadata filter, and that a
partitioned store physically cannot return another collection's vectors.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.db.vector_store import (
    ChromaVectorStore,
    LEGACY_COLLECTION,
    build_where,
    hnsw_metadata,
    partition_name,
)
from app.models.schemas import Chunk, NodeType

VERSION = "test-model@3"


def _settings():
    return SimpleNamespace(
        hnsw_space="ip", hnsw_construction_ef=200, hnsw_m=32, hnsw_search_ef=100
    )


def _chunk(chunk_id: str, collection_id: str, document_id: str = "d1") -> Chunk:
    return Chunk(
        chunk_id=chunk_id, document_id=document_id, collection_id=collection_id,
        page_number=1, text=f"text {chunk_id}",
    )


def _store(tmp_path, partitioned: bool) -> ChromaVectorStore:
    return ChromaVectorStore(
        str(tmp_path / "chroma"), hnsw_metadata(_settings()),
        partitioned=partitioned, default_embedding_version=VERSION,
    )


# ── Partition naming ────────────────────────────────────────────────────────

def test_partition_name_is_chroma_legal_and_stable():
    name = partition_name("coll_ABC-123", VERSION)
    assert name == partition_name("coll_ABC-123", VERSION)
    assert name.startswith("kb_")
    assert 3 <= len(name) <= 63
    assert name.replace("_", "").replace("-", "").isalnum()


def test_partition_name_separates_collections_and_embedding_versions():
    assert partition_name("a", VERSION) != partition_name("b", VERSION)
    # A model swap must not land in the same index as the old model's vectors.
    assert partition_name("a", VERSION) != partition_name("a", "other@3")


# ── build_where ─────────────────────────────────────────────────────────────

def test_build_where_returns_none_when_nothing_to_filter():
    """The whole point of partitioning: the common query carries no filter."""
    assert build_where(None) is None


def test_build_where_keeps_per_request_narrowings():
    where = build_where(None, document_id="doc_1")
    assert where == {"document_id": "doc_1"}
    where = build_where(None, document_id="doc_1", node_types=[NodeType.TABLE])
    assert where == {"$and": [{"document_id": "doc_1"}, {"node_type": {"$in": ["table"]}}]}


def test_build_where_still_expresses_everything_for_the_legacy_index():
    where = build_where("c1", "doc_1", VERSION, [NodeType.TEXT])
    assert where["$and"] == [
        {"collection_id": "c1"},
        {"document_id": "doc_1"},
        {"embedding_version": VERSION},
        {"node_type": {"$in": ["text"]}},
    ]


# ── Write / read routing ────────────────────────────────────────────────────

def test_partitioned_add_writes_to_a_partition_not_the_legacy_index(tmp_path):
    store = _store(tmp_path, partitioned=True)
    store.add([_chunk("a1", "c1")], [[1.0, 0.0, 0.0]], embedding_version=VERSION)

    assert store.collection.count() == 0, "legacy index must stay untouched"
    partitions = store.list_partitions()
    assert len(partitions) == 1
    assert partitions[0]["collection_id"] == "c1"
    assert partitions[0]["embedding_version"] == VERSION
    assert partitions[0]["count"] == 1


def test_one_add_call_splits_across_collections(tmp_path):
    """The clone path can hand one add() chunks from two collections; neither
    may end up in the other's index."""
    store = _store(tmp_path, partitioned=True)
    store.add(
        [_chunk("a1", "c1"), _chunk("b1", "c2")],
        [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        embedding_version=VERSION,
    )
    by_collection = {p["collection_id"]: p["count"] for p in store.list_partitions()}
    assert by_collection == {"c1": 1, "c2": 1}


def test_partitioned_search_cannot_see_another_collection(tmp_path):
    """Isolation is structural, not filter-dependent: c1's index does not
    contain c2's vectors, so no forgotten `where` can leak them."""
    store = _store(tmp_path, partitioned=True)
    store.add(
        [_chunk("a1", "c1"), _chunk("secret", "c2")],
        [[1.0, 0.0, 0.0], [1.0, 0.0, 0.0]],  # identical vectors
        embedding_version=VERSION,
    )
    hits = store.search(
        query_embedding=[1.0, 0.0, 0.0], top_k=10,
        collection_id="c1", embedding_version=VERSION,
    )
    assert [h.chunk_id for h in hits] == ["a1"]


def test_partitioned_search_respects_document_scope(tmp_path):
    store = _store(tmp_path, partitioned=True)
    store.add(
        [_chunk("a1", "c1", "doc_a"), _chunk("b1", "c1", "doc_b")],
        [[1.0, 0.0, 0.0], [0.9, 0.1, 0.0]],
        embedding_version=VERSION,
    )
    hits = store.search(
        query_embedding=[1.0, 0.0, 0.0], top_k=10, collection_id="c1",
        document_id="doc_b", embedding_version=VERSION,
    )
    assert [h.chunk_id for h in hits] == ["b1"]


def test_search_falls_back_to_legacy_index_when_no_partition_exists(tmp_path):
    """An existing deployment that flips the flag on keeps answering from the
    legacy index until the migration has run."""
    legacy = _store(tmp_path, partitioned=False)
    legacy.add([_chunk("a1", "c1")], [[1.0, 0.0, 0.0]], embedding_version=VERSION)
    assert legacy.collection.count() == 1

    partitioned = _store(tmp_path, partitioned=True)
    assert partitioned.list_partitions() == []
    hits = partitioned.search(
        query_embedding=[1.0, 0.0, 0.0], top_k=5,
        collection_id="c1", embedding_version=VERSION,
    )
    assert [h.chunk_id for h in hits] == ["a1"]


def test_embedding_version_mismatch_returns_nothing(tmp_path):
    """A model swap must not silently match the old model's vectors."""
    store = _store(tmp_path, partitioned=True)
    store.add([_chunk("a1", "c1")], [[1.0, 0.0, 0.0]], embedding_version=VERSION)
    hits = store.search(
        query_embedding=[1.0, 0.0, 0.0], top_k=5,
        collection_id="c1", embedding_version="new-model@3",
    )
    assert hits == []


# ── Migration ───────────────────────────────────────────────────────────────

def test_migration_copies_without_destroying_the_legacy_index(tmp_path):
    legacy = _store(tmp_path, partitioned=False)
    legacy.add(
        [_chunk("a1", "c1"), _chunk("a2", "c1")],
        [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        embedding_version=VERSION,
    )

    store = _store(tmp_path, partitioned=True)
    assert store.migrate_collection_to_partition("c1", VERSION) == 2
    # Non-destructive: a rollback to the unpartitioned layout loses nothing.
    assert store.collection.count() == 2
    assert store.list_partitions()[0]["count"] == 2

    # Idempotent.
    assert store.migrate_collection_to_partition("c1", VERSION) == 2
    assert store.list_partitions()[0]["count"] == 2


def test_migrated_vectors_are_byte_identical(tmp_path):
    legacy = _store(tmp_path, partitioned=False)
    legacy.add([_chunk("a1", "c1")], [[0.6, 0.8, 0.0]], embedding_version=VERSION)
    before = legacy.get_embeddings(["a1"])["a1"]

    store = _store(tmp_path, partitioned=True)
    store.migrate_collection_to_partition("c1", VERSION)
    after = store.get_embeddings(["a1"])["a1"]
    assert [round(v, 6) for v in after] == [round(v, 6) for v in before]


def test_migration_refuses_on_an_unpartitioned_store(tmp_path):
    store = _store(tmp_path, partitioned=False)
    with pytest.raises(RuntimeError, match="Partitioning is disabled"):
        store.migrate_collection_to_partition("c1", VERSION)


# ── Deletes cover every index ───────────────────────────────────────────────

def test_delete_document_sweeps_partitions_and_legacy(tmp_path):
    legacy = _store(tmp_path, partitioned=False)
    legacy.add([_chunk("old", "c1", "doc_a")], [[1.0, 0.0, 0.0]], embedding_version=VERSION)

    store = _store(tmp_path, partitioned=True)
    store.add([_chunk("new", "c1", "doc_a")], [[1.0, 0.0, 0.0]], embedding_version=VERSION)
    assert store.count() == 2

    store.delete_document("doc_a")
    assert store.count() == 0, "a partially-migrated document must delete completely"


def test_delete_collection_drops_the_partition(tmp_path):
    store = _store(tmp_path, partitioned=True)
    store.add([_chunk("a1", "c1"), _chunk("b1", "c2")], [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
              embedding_version=VERSION)
    store.delete_collection("c1")
    assert [p["collection_id"] for p in store.list_partitions()] == ["c2"]


def test_count_and_version_stats_span_every_index(tmp_path):
    legacy = _store(tmp_path, partitioned=False)
    legacy.add([_chunk("old", "c1")], [[1.0, 0.0, 0.0]], embedding_version="v1@3")

    store = _store(tmp_path, partitioned=True)
    store.add([_chunk("new", "c1")], [[0.0, 1.0, 0.0]], embedding_version=VERSION)
    assert store.count() == 2
    assert store.version_stats() == {"v1@3": 1, VERSION: 1}


# ── search_ef regression ────────────────────────────────────────────────────

def test_search_ef_update_survives_the_distance_function_guard(tmp_path):
    """Chroma rejects a metadata update carrying hnsw:space, which used to make
    every search_ef update fail silently."""
    store = _store(tmp_path, partitioned=False)
    store._ensure_search_ef(321)
    handle = store.client.get_collection(name=LEGACY_COLLECTION)
    assert dict(handle.metadata or {})["hnsw:search_ef"] == 321
