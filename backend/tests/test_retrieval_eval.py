"""
Tests for the offline retrieval evaluation harness.

Metric expectations are hand-computed for:
  ranked = [a, b, c, d, e], relevant = {b, d, x}, k = 5
    recall    = 2/3
    precision = 2/5
    hit_rate  = 1
    mrr       = 1/2        (first relevant 'b' at rank 2)
    ndcg      = (1/log2 3 + 1/log2 5) / (1/log2 2 + 1/log2 3 + 1/log2 4)
    map       = (1/2 + 2/4) / 3
"""
from __future__ import annotations

import pytest

from app.models.schemas import RetrievalStrategy, RetrievedChunk
from app.services.evaluation import retrieval_eval as re


def _chunk(chunk_id: str, document_id: str = "doc_1") -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id, document_id=document_id, collection_id="col_1",
        page_number=1, text=chunk_id, score=1.0,
    )


class FakeRetriever:
    """Returns a fixed ranked chunk list per question; records calls."""

    def __init__(self, mapping: dict[str, list[RetrievedChunk]]):
        self.mapping = mapping
        self.calls: list[tuple] = []

    def retrieve(self, query, collection_id, top_k, document_id=None, strategy=None):
        self.calls.append((query, strategy, top_k))
        return self.mapping[query][:top_k]


RANKED = ["a", "b", "c", "d", "e"]
RELEVANT = {"b", "d", "x"}


# -- Metric functions ------------------------------------------------------

def test_recall_at_k():
    assert re.recall_at_k(RANKED, RELEVANT, 5) == pytest.approx(2 / 3)
    assert re.recall_at_k(RANKED, RELEVANT, 2) == pytest.approx(1 / 3)


def test_precision_at_k():
    assert re.precision_at_k(RANKED, RELEVANT, 5) == pytest.approx(0.4)
    assert re.precision_at_k(RANKED, RELEVANT, 2) == pytest.approx(0.5)


def test_hit_rate_at_k():
    assert re.hit_rate_at_k(RANKED, RELEVANT, 5) == 1.0
    assert re.hit_rate_at_k(["a", "c"], RELEVANT, 2) == 0.0


def test_mrr_at_k():
    assert re.mrr_at_k(RANKED, RELEVANT, 5) == pytest.approx(0.5)
    assert re.mrr_at_k(["a", "c", "e"], RELEVANT, 3) == 0.0


def test_ndcg_at_k():
    assert re.ndcg_at_k(RANKED, RELEVANT, 5) == pytest.approx(0.49819, abs=1e-4)
    assert re.ndcg_at_k(RANKED, RELEVANT, 2) == pytest.approx(0.38685, abs=1e-4)


def test_map_at_k():
    assert re.average_precision_at_k(RANKED, RELEVANT, 5) == pytest.approx(1 / 3)


def test_metrics_handle_empty_relevant():
    assert re.recall_at_k(RANKED, set(), 5) == 0.0
    assert re.average_precision_at_k(RANKED, set(), 5) == 0.0


# -- Relevance resolution --------------------------------------------------

def test_resolve_relevance_chunk_level():
    item = re.BenchmarkItem(
        id="q", question="?", collection_id="col_1", relevant_chunk_ids=["b"]
    )
    retrieved = [_chunk("a"), _chunk("b"), _chunk("c")]
    ranked, relevant, level = re.resolve_relevance(item, retrieved)
    assert level == "chunk"
    assert ranked == ["a", "b", "c"]
    assert relevant == {"b"}


def test_resolve_relevance_document_level_dedupes_keeping_best_rank():
    item = re.BenchmarkItem(
        id="q", question="?", collection_id="col_1", relevant_document_ids=["doc2"]
    )
    retrieved = [
        _chunk("a", "doc1"), _chunk("b", "doc1"),
        _chunk("c", "doc2"), _chunk("d", "doc3"),
    ]
    ranked, relevant, level = re.resolve_relevance(item, retrieved)
    assert level == "document"
    assert ranked == ["doc1", "doc2", "doc3"]  # doc1 collapsed to one entry
    assert relevant == {"doc2"}


def test_benchmark_item_requires_some_relevance():
    with pytest.raises(ValueError):
        re.BenchmarkItem(id="q", question="?", collection_id="col_1")


# -- Runner / aggregation --------------------------------------------------

def test_evaluate_strategy_aggregates_document_level():
    items = [
        re.BenchmarkItem(
            id="q1", question="q1", collection_id="col_1", relevant_document_ids=["docA"]
        ),
        re.BenchmarkItem(
            id="q2", question="q2", collection_id="col_1", relevant_document_ids=["docZ"]
        ),
    ]
    service = FakeRetriever({
        "q1": [_chunk("c1", "docA"), _chunk("c2", "docB")],  # relevant at rank 1
        "q2": [_chunk("c3", "docB"), _chunk("c4", "docZ")],  # relevant at rank 2
    })
    report = re.evaluate_strategy(service, items, RetrievalStrategy.HYBRID_RRF, k=5)

    assert report.num_queries == 2
    assert report.strategy == "hybrid_rrf"
    m = report.mean_metrics
    assert m["recall"] == pytest.approx(1.0)
    assert m["precision"] == pytest.approx(0.2)       # mean of 1/5, 1/5
    assert m["hit_rate"] == pytest.approx(1.0)
    assert m["mrr"] == pytest.approx(0.75)            # mean of 1, 1/2
    assert m["map"] == pytest.approx(0.75)
    assert m["ndcg"] == pytest.approx(0.8155, abs=1e-4)  # mean of 1, 0.63093
    # The requested strategy is threaded through to the retriever.
    assert all(call[1] == RetrievalStrategy.HYBRID_RRF for call in service.calls)


def test_compare_strategies_one_report_each_and_table_renders():
    items = [
        re.BenchmarkItem(
            id="q1", question="q1", collection_id="col_1", relevant_document_ids=["docA"]
        ),
    ]
    service = FakeRetriever({"q1": [_chunk("c1", "docA")]})
    strategies = [RetrievalStrategy.DENSE, RetrievalStrategy.HYBRID_RRF]
    reports = re.compare_strategies(service, items, strategies, k=5)

    assert [r.strategy for r in reports] == ["dense", "hybrid_rrf"]
    table = re.format_comparison_table(reports)
    assert "dense" in table and "hybrid_rrf" in table
    assert "recall@5" in table
