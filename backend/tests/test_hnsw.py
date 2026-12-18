"""Tests for HNSW index configuration and end-to-end retrieval."""
from __future__ import annotations

from types import SimpleNamespace

from app.core.config import Settings
from app.db.vector_store import ChromaVectorStore, hnsw_metadata
from app.models.schemas import Chunk


def _settings():
    return SimpleNamespace(
        hnsw_space="ip", hnsw_construction_ef=200, hnsw_m=32, hnsw_search_ef=100
    )


def test_hnsw_metadata_builds_expected_keys():
    settings = SimpleNamespace(
        hnsw_space="ip", hnsw_construction_ef=200, hnsw_m=32, hnsw_search_ef=100
    )
    meta = hnsw_metadata(settings)
    assert meta == {
        "hnsw:space": "ip",
        "hnsw:construction_ef": 200,
        "hnsw:M": 32,
        "hnsw:search_ef": 100,
    }


def test_hnsw_defaults_favour_recall_over_chroma_stock():
    s = Settings()
    # Chroma's stock defaults are search_ef=10, M=16; ours are higher for recall.
    assert s.hnsw_search_ef >= 50
    assert s.hnsw_m >= 16
    assert s.hnsw_construction_ef >= 100
    assert s.hnsw_space == "ip"


def _chunk(cid):
    return Chunk(chunk_id=cid, document_id="d1", collection_id="c1", page_number=1, text=cid)


def test_hnsw_index_builds_and_retrieves_nearest_neighbor(tmp_path):
    """End-to-end: build a real HNSW index with our params, add vectors, and
    confirm search returns the correct nearest neighbor (retrieval works)."""
    vs = ChromaVectorStore(str(tmp_path / "chroma"), hnsw_metadata(_settings()))

    # The HNSW params are actually applied to the collection.
    meta = dict(vs.collection.metadata or {})
    assert meta["hnsw:M"] == 32
    assert meta["hnsw:construction_ef"] == 200
    assert meta["hnsw:search_ef"] == 100
    assert meta["hnsw:space"] == "ip"

    # Three orthogonal vectors; a query closest to A must return A first.
    chunks = [_chunk("A"), _chunk("B"), _chunk("C")]
    embeddings = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    vs.add(chunks, embeddings, embedding_version="test@3")

    assert vs.count() == 3

    results = vs.search(
        query_embedding=[0.9, 0.1, 0.0], top_k=3,
        collection_id="c1", embedding_version="test@3",
    )
    assert [r.chunk_id for r in results] == ["A", "B", "C"]  # ranked by similarity


def test_hnsw_recreate_collection_preserves_params(tmp_path):
    vs = ChromaVectorStore(str(tmp_path / "chroma"), hnsw_metadata(_settings()))
    vs.add([_chunk("A")], [[1.0, 0.0, 0.0]], embedding_version="test@3")
    assert vs.count() == 1

    vs.recreate_collection()  # drops + rebuilds with the same HNSW params
    assert vs.count() == 0
    meta = dict(vs.collection.metadata or {})
    assert meta["hnsw:M"] == 32 and meta["hnsw:search_ef"] == 100
