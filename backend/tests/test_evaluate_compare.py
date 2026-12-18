"""Tests for the in-house vs RAGAS comparison endpoint (offline, mocked)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.main import app
from app.models.schemas import EvaluationMetrics, RetrievedChunk


class _FakeStore:
    def get_collection(self, cid):
        return {"id": cid}


class _FakeRetrieval:
    def retrieve(self, query, collection_id, top_k, document_id=None, strategy=None):
        return [RetrievedChunk(
            chunk_id="a", document_id="d", collection_id="c",
            page_number=1, text="ctx", score=0.9,
        )]


class _FakeReranker:
    def rerank(self, query, chunks, top_k=None):
        return chunks if top_k is None else chunks[:top_k]


class _FakeGeneration:
    def generate(self, query, chunks, **kwargs):
        return "the answer [1].", [], "PROMPT"


def _inhouse_metrics():
    return EvaluationMetrics(
        context_precision=0.6, context_recall=0.9, faithfulness=0.86,
        answer_relevance=1.0, hit_rate=1.0, mrr=1.0, ndcg=1.0,
    )


@pytest.fixture
def client():
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: _FakeStore()
    app.dependency_overrides[deps.get_retrieval_service] = lambda: _FakeRetrieval()
    app.dependency_overrides[deps.get_reranker_service] = lambda: _FakeReranker()
    app.dependency_overrides[deps.get_generation_service] = lambda: _FakeGeneration()
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_compare_without_ragas_returns_inhouse_only(client, monkeypatch):
    # In-house evaluator stubbed; RAGAS reported unavailable.
    monkeypatch.setattr(
        "app.api.evaluate.EvaluationService",
        lambda: type("E", (), {"evaluate": lambda self, **kw: _inhouse_metrics()})(),
    )
    monkeypatch.setattr("app.services.evaluation.ragas_eval.ragas_available", lambda: False)

    resp = client.post("/api/evaluate/compare", json={"query": "q", "collection_id": "c"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ragas_available"] is False
    assert body["ragas"] is None
    assert body["answer"] == "the answer [1]."
    # Rows carry in-house values, no ragas/delta, nothing comparable.
    row = {r["metric"]: r for r in body["rows"]}["faithfulness"]
    assert row["inhouse"] == 0.86 and row["ragas"] is None and row["comparable"] is False
    assert "not installed" in body["note"].lower()


def test_compare_with_ragas_and_ground_truth_compares_all_four(client, monkeypatch):
    """With a ground truth, RAGAS computes all four metrics -> full comparison."""
    monkeypatch.setattr(
        "app.api.evaluate.EvaluationService",
        lambda: type("E", (), {"evaluate": lambda self, **kw: _inhouse_metrics()})(),
    )
    monkeypatch.setattr("app.services.evaluation.ragas_eval.ragas_available", lambda: True)

    # RAGAS raw dict: faithfulness close (agree), precision far off (disagree).
    def _fake_ragas(question, answer, contexts, ground_truth=None):
        assert ground_truth == "the gold answer"       # threaded through
        return {
            "faithfulness": 0.80, "answer_relevancy": 0.95,
            "context_precision": 0.10, "context_recall": 0.88,
        }
    monkeypatch.setattr("app.api.evaluate.run_ragas_single", _fake_ragas, raising=False)
    monkeypatch.setattr("app.services.evaluation.ragas_eval.run_ragas_single", _fake_ragas)

    resp = client.post("/api/evaluate/compare", json={
        "query": "q", "collection_id": "c", "ground_truth": "the gold answer",
    })
    assert resp.status_code == 200
    body = resp.json()
    assert body["ragas_available"] is True and body["ground_truth_provided"] is True
    rows = {r["metric"]: r for r in body["rows"]}

    f = rows["faithfulness"]
    assert f["inhouse"] == 0.86 and f["ragas"] == 0.80
    assert f["delta"] == pytest.approx(-0.06)
    assert f["agree"] is True and f["comparable"] is True     # within 0.15

    p = rows["context_precision"]
    assert p["inhouse"] == 0.6 and p["ragas"] == 0.10
    assert p["agree"] is False and p["comparable"] is True    # 0.5 apart -> disagreement


def test_compare_without_ground_truth_marks_precision_recall_not_comparable(client, monkeypatch):
    """No ground truth: precision/recall must NOT be faked to 0.5 — they are
    reported as non-comparable with an explanatory note. Reference-free metrics
    (faithfulness, answer relevance) still compare."""
    monkeypatch.setattr(
        "app.api.evaluate.EvaluationService",
        lambda: type("E", (), {"evaluate": lambda self, **kw: _inhouse_metrics()})(),
    )
    monkeypatch.setattr("app.services.evaluation.ragas_eval.ragas_available", lambda: True)

    def _fake_ragas(question, answer, contexts, ground_truth=None):
        assert ground_truth is None                    # not passed when absent
        # RAGAS only returns reference-free metrics here.
        return {"faithfulness": 1.0, "answer_relevancy": 0.601}
    monkeypatch.setattr("app.api.evaluate.run_ragas_single", _fake_ragas, raising=False)
    monkeypatch.setattr("app.services.evaluation.ragas_eval.run_ragas_single", _fake_ragas)

    resp = client.post("/api/evaluate/compare", json={"query": "q", "collection_id": "c"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ground_truth_provided"] is False
    rows = {r["metric"]: r for r in body["rows"]}

    # Precision & recall: NOT faked, flagged non-comparable with a note.
    for m in ("context_precision", "context_recall"):
        assert rows[m]["ragas"] is None
        assert rows[m]["comparable"] is False
        assert rows[m]["agree"] is None
        assert "ground-truth" in rows[m]["note"].lower()

    # Reference-free metrics still compare. Answer relevance genuinely diverges.
    ar = rows["answer_relevance"]
    assert ar["ragas"] == 0.601 and ar["comparable"] is True
    assert ar["agree"] is False                        # 1.0 vs 0.60 -> diverges
    assert "ground-truth" in body["note"].lower()


def test_compare_unknown_collection_404(client):
    app.dependency_overrides[deps.get_metadata_store_dep] = lambda: type(
        "S", (), {"get_collection": lambda self, cid: None}
    )()
    resp = client.post("/api/evaluate/compare", json={"query": "q", "collection_id": "missing"})
    assert resp.status_code == 404
