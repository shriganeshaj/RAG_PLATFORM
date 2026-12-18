"""Document-scoped dense search without a metadata filter (ChromaVectorStore._overfetch_search).

The claim under test: when the unfiltered fetch contains at least top_k members of the requested
document(s), the answer is the document's true top-k, so the fast path returns what the exact filtered
query returns -- never a different or weaker set -- and it never leaves the partition or the authorised
document set. Real Chroma, synthetic clustered vectors, numpy brute force as ground truth.
"""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from app.db.vector_store import ChromaVectorStore, hnsw_metadata
from app.models.schemas import Chunk

VERSION = "t@1"
DIM = 32
K = 10


def _unit(x):
    return x / np.linalg.norm(x, axis=-1, keepdims=True)


@pytest.fixture()
def store_and_data(tmp_path):
    rng = np.random.default_rng(11)
    centres = _unit(rng.normal(size=(3, DIM)))
    sizes = {"docA": 240, "docB": 240, "docC": 60}
    chunks, vecs, doc_of = [], [], []
    n = 0
    for d, (doc, size) in enumerate(sizes.items()):
        v = _unit(centres[d] + 0.55 * rng.normal(size=(size, DIM)))
        for row in v:
            chunks.append(Chunk(chunk_id=f"{doc}-{n}", document_id=doc, collection_id="colX", page_number=1, text=f"t{n}"))
            vecs.append(row)
            doc_of.append(doc)
            n += 1
    settings = SimpleNamespace(hnsw_space="ip", hnsw_construction_ef=200, hnsw_m=32, hnsw_search_ef=200)
    store = ChromaVectorStore(str(tmp_path / "chroma"), hnsw_metadata(settings), partitioned=True,
                              default_embedding_version=VERSION)
    store.add(chunks, [list(map(float, r)) for r in vecs], VERSION)
    return store, np.array(vecs), doc_of, chunks, centres, rng


def _mode(monkeypatch, mode):
    monkeypatch.setattr("app.core.config.get_settings", lambda: SimpleNamespace(
        vector_doc_filter_mode=mode, vector_overfetch_max=400, vector_overfetch_min_matched=40))


def _truth(vecs, doc_of, q, docs, k=K):
    idx = [i for i, d in enumerate(doc_of) if d in docs]
    sims = vecs[idx] @ (q / np.linalg.norm(q))
    return {f"{doc_of[idx[j]]}" + "|" + str(idx[j]) for j in np.argsort(-sims)[:k]}


def _ids(chunks):
    return {c.chunk_id.split("-")[0] + "|" + c.chunk_id.split("-")[1] for c in chunks}


def test_overfetch_matches_the_exact_filtered_query_and_brute_force(store_and_data, monkeypatch):
    store, vecs, doc_of, chunks, centres, rng = store_and_data
    overlap_fast, overlap_filter, agree = [], [], []
    for _ in range(40):
        q = _unit(centres[rng.integers(0, 3)] + 0.5 * rng.normal(size=DIM))
        for doc in ("docA", "docB"):
            _mode(monkeypatch, "auto")
            fast = store.search(list(map(float, q)), K, "colX", document_id=doc, embedding_version=VERSION)
            _mode(monkeypatch, "filter")
            slow = store.search(list(map(float, q)), K, "colX", document_id=doc, embedding_version=VERSION)
            truth = _truth(vecs, doc_of, q, {doc})
            overlap_fast.append(len(_ids(fast) & truth) / K)
            overlap_filter.append(len(_ids(slow) & truth) / K)
            agree.append(len(_ids(fast) & _ids(slow)) / K)
            assert all(c.document_id == doc and c.collection_id == "colX" for c in fast), "scope escaped"
    assert store.search_stats["overfetch"] > 0, "the fast path never ran"
    assert np.mean(overlap_fast) >= np.mean(overlap_filter) - 0.01, (np.mean(overlap_fast), np.mean(overlap_filter))
    assert np.mean(overlap_fast) >= 0.97
    assert np.mean(agree) >= 0.95


def test_results_are_ordered_best_first_and_have_k_items(store_and_data, monkeypatch):
    store, vecs, doc_of, chunks, centres, rng = store_and_data
    _mode(monkeypatch, "auto")
    q = list(map(float, _unit(centres[0] + 0.3 * rng.normal(size=DIM))))
    out = store.search(q, K, "colX", document_id="docA", embedding_version=VERSION)
    assert len(out) == K
    scores = [c.score for c in out]                 # distances: ascending = best first
    assert scores == sorted(scores)


def test_falls_back_to_the_filtered_query_when_too_few_members_are_near(store_and_data, monkeypatch):
    """docC is small and far from the query: the unfiltered fetch cannot contain K of its members, so the
    exact filtered query must answer, and it must return the same thing as filter mode."""
    store, vecs, doc_of, chunks, centres, rng = store_and_data
    q = list(map(float, _unit(-centres[2] + 0.2 * rng.normal(size=DIM))))
    _mode(monkeypatch, "auto")
    before = dict(store.search_stats)
    fast = store.search(q, K, "colX", document_id="docC", embedding_version=VERSION)
    _mode(monkeypatch, "filter")
    slow = store.search(q, K, "colX", document_id="docC", embedding_version=VERSION)
    assert len(fast) == K and _ids(fast) == _ids(slow)
    assert store.search_stats["overfetch"] == before["overfetch"] or store.search_stats["overfetch_fallback"] > before["overfetch_fallback"]


def test_authorised_set_never_leaks_other_documents(store_and_data, monkeypatch):
    store, vecs, doc_of, chunks, centres, rng = store_and_data
    _mode(monkeypatch, "auto")
    q = list(map(float, _unit(centres[1] + 0.2 * rng.normal(size=DIM))))      # nearest to docB
    out = store.search(q, K, "colX", embedding_version=VERSION, document_ids=["docA"])
    assert out and {c.document_id for c in out} == {"docA"}, "an unauthorised document came back"
    assert store.search(q, K, "colX", embedding_version=VERSION, document_ids=[]) == []
    other = store.search(q, K, "other_collection", document_id="docA", embedding_version=VERSION)
    assert other == [], "a different knowledge base must not see this partition"


def test_a_write_invalidates_the_share_cache(store_and_data, monkeypatch):
    store, vecs, doc_of, chunks, centres, rng = store_and_data
    part = store._partition_for("colX", VERSION, create=False)
    first, _ = store._doc_share(part, ["docC"])
    assert first == 60
    extra = [Chunk(chunk_id=f"docC-new{i}", document_id="docC", collection_id="colX", page_number=1, text="x") for i in range(5)]
    store.add(extra, [list(map(float, _unit(rng.normal(size=DIM)))) for _ in range(5)], VERSION)
    again, _ = store._doc_share(part, ["docC"])
    assert again == 65, "stale share would mis-size the fetch"
    store.delete_document("docC")
    assert store._doc_share(part, ["docC"])[0] == 0


def test_filter_mode_is_the_old_behaviour(store_and_data, monkeypatch):
    store, vecs, doc_of, chunks, centres, rng = store_and_data
    _mode(monkeypatch, "filter")
    before = store.search_stats["overfetch"]
    q = list(map(float, _unit(centres[0])))
    store.search(q, K, "colX", document_id="docA", embedding_version=VERSION)
    assert store.search_stats["overfetch"] == before and store.search_stats["filtered"] >= 1


def test_a_hard_modality_filter_always_uses_the_exact_filter(store_and_data, monkeypatch):
    from app.models.schemas import NodeType

    store, vecs, doc_of, chunks, centres, rng = store_and_data
    _mode(monkeypatch, "auto")
    before = store.search_stats["overfetch"]
    store.search(list(map(float, _unit(centres[0]))), K, "colX", document_id="docA",
                 embedding_version=VERSION, node_types=[NodeType.TEXT])
    assert store.search_stats["overfetch"] == before
