"""Regression for a real ingestion failure: Chroma's SQLite-backed client
rejects a single add/upsert call above a fixed size (derived from SQLite's
own parameter limit). A large document's chunk count can exceed it in one
call — hit in practice on an unabridged book: "Batch size 6044 exceeds
maximum batch size 5461", document left in status=failed with 0 chunks
indexed. ChromaVectorStore.add() now splits into sub-batches capped by
Chroma's own reported client.get_max_batch_size(), read dynamically rather
than hardcoded.
"""
from __future__ import annotations

from app.db.vector_store import ChromaVectorStore
from app.models.schemas import Chunk


def _chunk(cid: str) -> Chunk:
    return Chunk(chunk_id=cid, document_id="d1", collection_id="c1", page_number=1, text=cid)


def test_add_splits_into_batches_when_over_the_max_batch_size(tmp_path, monkeypatch):
    vs = ChromaVectorStore(str(tmp_path / "chroma"))
    monkeypatch.setattr(vs, "_max_upsert_batch_size", lambda: 3)

    calls: list[int] = []
    real_upsert = vs.collection.upsert

    def counting_upsert(**kwargs):
        calls.append(len(kwargs["ids"]))
        return real_upsert(**kwargs)

    vs.collection.upsert = counting_upsert

    n = 10
    chunks = [_chunk(f"c{i}") for i in range(n)]
    embeddings = [[float(i), 0.0, 0.0] for i in range(n)]
    vs.add(chunks, embeddings, embedding_version="test@3")

    # 10 items at a cap of 3 per call -> 4 calls (3,3,3,1), never one call of 10.
    assert calls == [3, 3, 3, 1]
    assert all(c <= 3 for c in calls)
    assert vs.count() == n


def test_add_still_works_in_a_single_batch_when_under_the_limit(tmp_path):
    """The common case (small/medium documents) is unaffected — one call,
    same as before this fix."""
    vs = ChromaVectorStore(str(tmp_path / "chroma"))
    chunks = [_chunk("a"), _chunk("b")]
    embeddings = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
    vs.add(chunks, embeddings, embedding_version="test@3")
    assert vs.count() == 2


def test_max_upsert_batch_size_reads_the_real_chroma_client_value(tmp_path):
    """Not hardcoded — reflects whatever the installed Chroma/SQLite build
    actually enforces (5461 at the time this bug was found, but this must
    keep working if that number changes with a Chroma upgrade)."""
    vs = ChromaVectorStore(str(tmp_path / "chroma"))
    assert vs._max_upsert_batch_size() == vs.client.get_max_batch_size()
    assert vs._max_upsert_batch_size() > 0


def test_max_upsert_batch_size_falls_back_safely_if_the_client_api_changes(tmp_path, monkeypatch):
    vs = ChromaVectorStore(str(tmp_path / "chroma"))

    def broken():
        raise AttributeError("get_max_batch_size removed in a future chromadb version")

    monkeypatch.setattr(vs.client, "get_max_batch_size", broken)
    assert vs._max_upsert_batch_size() == 2000
