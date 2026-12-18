"""
Unit tests for the configurable retrieval strategies.

Fusion expectations are hand-computed from the fixed fake result sets below:

  dense  (Chroma distance, lower=better):  [A=0.1, B=0.2, C=0.3]
  sparse (inverted BM25,   higher=better): [B=5.0, D=3.0, A=1.0]

Overlap: A and B appear in both sources; C is dense-only; D is sparse-only.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.models.schemas import RetrievalStrategy
from app.services.retrieval.retrieval_service import RetrievalService
from tests.conftest import FakeMetadataStore, FakeVectorStore, make_chunk


def _settings(**overrides):
    base = dict(
        retrieval_strategy=RetrievalStrategy.HYBRID_RRF.value,
        retrieval_candidate_k=20,
        rrf_k=60,
        dense_weight=0.5,
        sparse_weight=0.5,
        embedding_version="test-model@1024",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _service(settings=None, dense=None, sparse=None):
    dense = dense if dense is not None else [
        make_chunk("A", 0.1), make_chunk("B", 0.2), make_chunk("C", 0.3),
    ]
    sparse = sparse if sparse is not None else [
        make_chunk("B", 5.0), make_chunk("D", 3.0), make_chunk("A", 1.0),
    ]
    vstore = FakeVectorStore(dense)
    mstore = FakeMetadataStore(sparse)
    svc = RetrievalService(vstore, mstore, settings=settings or _settings())
    return svc, vstore, mstore


def _ids(results):
    return [c.chunk_id for c in results]


def _retrieve(svc, top_k=10, strategy=None):
    return svc.retrieve(
        query="q", collection_id="col_1", top_k=top_k, strategy=strategy,
    )


# -- Single-source strategies ---------------------------------------------

def test_dense_strategy_returns_only_dense_in_order():
    svc, vstore, _ = _service(settings=_settings(retrieval_strategy="dense"))
    results = _retrieve(svc, top_k=3)
    assert _ids(results) == ["A", "B", "C"]
    # Single-source strategies fetch exactly top_k, not the candidate pool.
    assert vstore.last_top_k == 3


def test_sparse_strategy_returns_only_sparse_in_order():
    svc, _, mstore = _service(settings=_settings(retrieval_strategy="sparse"))
    results = _retrieve(svc, top_k=3)
    assert _ids(results) == ["B", "D", "A"]
    assert mstore.last_top_k == 3


# -- RRF fusion ------------------------------------------------------------

def test_rrf_fusion_order_and_dedup():
    svc, _, _ = _service(settings=_settings(retrieval_strategy="hybrid_rrf"))
    results = _retrieve(svc, top_k=10)
    # Hand-computed RRF (k=60): B > A > D > C; A and B deduped to one entry each.
    assert _ids(results) == ["B", "A", "D", "C"]
    assert len(results) == 4  # 4 unique chunks across the two sources


def test_rrf_overfetches_candidate_pool():
    svc, vstore, mstore = _service(
        settings=_settings(retrieval_strategy="hybrid_rrf", retrieval_candidate_k=20)
    )
    _retrieve(svc, top_k=2)
    # Hybrid fetches max(top_k, candidate_k)=20 from each source before fusing.
    assert vstore.last_top_k == 20
    assert mstore.last_top_k == 20


def test_rrf_respects_top_k_truncation():
    svc, _, _ = _service(settings=_settings(retrieval_strategy="hybrid_rrf"))
    results = _retrieve(svc, top_k=2)
    assert _ids(results) == ["B", "A"]


# -- Weighted fusion -------------------------------------------------------

def test_weighted_fusion_balanced_weights():
    svc, _, _ = _service(settings=_settings(retrieval_strategy="hybrid_weighted"))
    results = _retrieve(svc, top_k=10)
    # Hand-computed: B=0.75, A=0.5, D=0.25, C=0.0
    assert _ids(results) == ["B", "A", "D", "C"]
    by_id = {c.chunk_id: c.score for c in results}
    assert by_id["B"] == pytest.approx(0.75)
    assert by_id["A"] == pytest.approx(0.5)
    assert by_id["D"] == pytest.approx(0.25)
    assert by_id["C"] == pytest.approx(0.0)


def test_weighted_fusion_dense_only_weight():
    # w_sparse=0 => ranking driven purely by dense normalization (A best).
    svc, _, _ = _service(
        settings=_settings(
            retrieval_strategy="hybrid_weighted", dense_weight=1.0, sparse_weight=0.0
        )
    )
    results = _retrieve(svc, top_k=10)
    assert _ids(results)[:2] == ["A", "B"]


def test_weighted_fusion_single_result_normalizes_to_one():
    svc, _, _ = _service(
        settings=_settings(retrieval_strategy="hybrid_weighted"),
        dense=[make_chunk("A", 0.42)],
        sparse=[],
    )
    results = _retrieve(svc, top_k=10)
    # Single dense result, zero span => normalized 1.0, weighted by 0.5.
    assert _ids(results) == ["A"]
    assert results[0].score == pytest.approx(0.5)


# -- Per-request override & edge cases ------------------------------------

def test_request_strategy_overrides_configured_default():
    # Configured default is hybrid_rrf; request asks for dense explicitly.
    svc, _, _ = _service(settings=_settings(retrieval_strategy="hybrid_rrf"))
    results = _retrieve(svc, top_k=3, strategy=RetrievalStrategy.DENSE)
    assert _ids(results) == ["A", "B", "C"]


def test_empty_sources_return_empty():
    svc, _, _ = _service(
        settings=_settings(retrieval_strategy="hybrid_rrf"), dense=[], sparse=[]
    )
    assert _retrieve(svc, top_k=5) == []
