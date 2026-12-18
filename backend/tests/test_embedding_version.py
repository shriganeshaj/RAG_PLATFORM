"""Tests for embedding versioning: the where-filter, version propagation,
the config identifier, and chunk round-trip used by the re-index tool."""
from __future__ import annotations

from types import SimpleNamespace

from app.core.config import Settings
from app.db.metadata_store import MetadataStore
from app.db.vector_store import build_where
from app.models.schemas import Chunk, RetrievalStrategy
from app.services.retrieval.retrieval_service import RetrievalService
from tests.conftest import FakeMetadataStore, FakeVectorStore, make_chunk


# -- Version identifier ----------------------------------------------------

def test_embedding_version_includes_model_and_dim():
    s = Settings(embedding_model="BAAI/bge-m3", embedding_dim=1024)
    assert s.embedding_version == "BAAI/bge-m3@1024"
    # Changing model OR dim changes the version (so a swap is detectable).
    assert Settings(embedding_model="other", embedding_dim=1024).embedding_version != s.embedding_version
    assert Settings(embedding_model="BAAI/bge-m3", embedding_dim=768).embedding_version != s.embedding_version


# -- Chroma where-filter builder ------------------------------------------

def test_build_where_collection_only_is_bare():
    assert build_where("col_1") == {"collection_id": "col_1"}


def test_build_where_wraps_multiple_conditions_in_and():
    where = build_where("col_1", document_id="doc_1", embedding_version="m@1024")
    assert where == {
        "$and": [
            {"collection_id": "col_1"},
            {"document_id": "doc_1"},
            {"embedding_version": "m@1024"},
        ]
    }


def test_build_where_version_only_added_when_present():
    where = build_where("col_1", embedding_version="m@1024")
    assert where == {"$and": [{"collection_id": "col_1"}, {"embedding_version": "m@1024"}]}


# -- Retrieval propagates the current version to the vector store ----------

def test_dense_search_filters_by_current_embedding_version():
    settings = SimpleNamespace(
        retrieval_strategy=RetrievalStrategy.DENSE.value,
        retrieval_candidate_k=20, rrf_k=60, dense_weight=0.5, sparse_weight=0.5,
        embedding_version="curr@1024",
    )
    vstore = FakeVectorStore([make_chunk("A", 0.1)])
    mstore = FakeMetadataStore([])
    svc = RetrievalService(vstore, mstore, settings=settings)

    svc.retrieve(query="q", collection_id="col_1", top_k=3)
    assert vstore.last_embedding_version == "curr@1024"


# -- Re-index source: list_all_chunks round-trip --------------------------

def test_list_all_chunks_round_trip(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    chunks = [
        Chunk(chunk_id="c1", document_id="d1", collection_id="col_1", page_number=1, text="alpha"),
        Chunk(chunk_id="c2", document_id="d1", collection_id="col_1", page_number=2, text="beta"),
        Chunk(chunk_id="c3", document_id="d2", collection_id="col_2", page_number=1, text="gamma"),
    ]
    store.add_chunks_to_fts(chunks)

    all_chunks = store.list_all_chunks()
    assert {c.chunk_id for c in all_chunks} == {"c1", "c2", "c3"}

    col1 = store.list_all_chunks(collection_id="col_1")
    assert {c.chunk_id for c in col1} == {"c1", "c2"}
    assert {c.text for c in col1} == {"alpha", "beta"}
