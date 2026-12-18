"""Tests for the RAGAS integration plumbing (no network, no ragas required).

The RAGAS call itself needs the library + live endpoints, so we test the parts
we own: dataset construction, availability guard, and context collection.
"""
from __future__ import annotations

import pytest

from app.models.schemas import RetrievalStrategy, RetrievedChunk
from app.services.evaluation import ragas_eval, retrieval_eval as re_eval


# -- Dataset construction --------------------------------------------------

def test_build_ragas_dataset_dict_shapes():
    ds = ragas_eval.build_ragas_dataset_dict(
        questions=["q1", "q2"],
        contexts=[["c1a", "c1b"], ["c2a"]],
        ground_truths=["a1", "a2"],
    )
    assert ds["question"] == ["q1", "q2"]
    assert ds["contexts"] == [["c1a", "c1b"], ["c2a"]]
    assert ds["ground_truth"] == ["a1", "a2"]


def test_build_ragas_dataset_dict_length_mismatch_raises():
    with pytest.raises(ValueError):
        ragas_eval.build_ragas_dataset_dict(["q1"], [["c"]], ["a1", "a2"])


def test_run_ragas_retrieval_without_ragas_raises(monkeypatch):
    monkeypatch.setattr(ragas_eval, "ragas_available", lambda: False)
    with pytest.raises(RuntimeError):
        ragas_eval.run_ragas_retrieval(["q"], [["c"]], ["a"])


def test_ragas_available_returns_bool():
    assert isinstance(ragas_eval.ragas_available(), bool)


# -- Context collection (feeds RAGAS) --------------------------------------

class _FakeRetriever:
    def __init__(self, mapping):
        self.mapping = mapping

    def retrieve(self, query, collection_id, top_k, document_id=None, strategy=None):
        return self.mapping[query][:top_k]


def _chunk(cid, text):
    return RetrievedChunk(
        chunk_id=cid, document_id="d", collection_id="c", page_number=1, text=text, score=1.0
    )


def test_score_clamps_and_defaults():
    assert ragas_eval._score(0.8) == 0.8
    assert ragas_eval._score(1.5) == 1.0
    assert ragas_eval._score(-0.2) == 0.0
    assert ragas_eval._score(None, default=0.5) == 0.5
    assert ragas_eval._score(float("nan"), default=0.3) == 0.3


def test_ragas_evaluation_service_maps_scores_to_metrics(monkeypatch):
    # Stub the RAGAS call and the in-house ranking so no network/ragas is needed.
    monkeypatch.setattr(
        ragas_eval, "run_ragas_single",
        lambda q, a, c, gt=None: {
            "faithfulness": 0.9, "answer_relevancy": 0.8,
            "context_precision": 0.7, "context_recall": 0.6,
        },
    )
    svc = ragas_eval.RagasEvaluationService()
    monkeypatch.setattr(
        svc._inhouse, "evaluate_ranking",
        lambda q, chunks: {"context_precision": 0.5, "hit_rate": 1.0, "mrr": 0.5, "ndcg": 0.9},
    )
    m = svc.evaluate("q", [_chunk("a", "ctx")], "the answer")
    assert m.faithfulness == 0.9
    assert m.answer_relevance == 0.8
    assert m.context_precision == 0.7
    assert m.context_recall == 0.6
    # Rank metrics come from the in-house ranking judge (RAGAS doesn't compute them).
    assert m.hit_rate == 1.0 and m.mrr == 0.5 and m.ndcg == 0.9


def test_ragas_evaluation_service_falls_back_on_failure(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("ragas exploded")

    monkeypatch.setattr(ragas_eval, "run_ragas_single", boom)
    svc = ragas_eval.RagasEvaluationService()
    monkeypatch.setattr(
        svc._inhouse, "evaluate_ranking",
        lambda q, chunks: {"context_precision": 0.5, "hit_rate": 1.0, "mrr": 1.0, "ndcg": 1.0},
    )
    from app.models.schemas import EvaluationMetrics
    monkeypatch.setattr(
        svc._inhouse, "evaluate",
        lambda q, chunks, answer, ground_truth=None, evidence=None: EvaluationMetrics(
            context_precision=0.11, context_recall=0.11, faithfulness=0.11, answer_relevance=0.11
        ),
    )
    m = svc.evaluate("q", [_chunk("a", "ctx")], "ans")
    assert m.faithfulness == 0.11  # in-house fallback result


def test_get_evaluation_service_falls_back_when_ragas_missing(monkeypatch):
    from app.api import deps
    from app.services.evaluation.evaluation_service import EvaluationService

    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: __import__("types").SimpleNamespace(evaluation_backend="ragas"),
    )
    monkeypatch.setattr("app.services.evaluation.ragas_eval.ragas_available", lambda: False)
    assert isinstance(deps.get_evaluation_service(), EvaluationService)


def test_collect_contexts_returns_chunk_texts_per_item():
    items = [
        re_eval.BenchmarkItem(id="q1", question="q1", collection_id="c", relevant_document_ids=["d"]),
        re_eval.BenchmarkItem(id="q2", question="q2", collection_id="c", relevant_document_ids=["d"]),
    ]
    service = _FakeRetriever({
        "q1": [_chunk("a", "alpha text"), _chunk("b", "beta text")],
        "q2": [_chunk("c", "gamma text")],
    })
    contexts = re_eval.collect_contexts(service, items, RetrievalStrategy.HYBRID_RRF, k=5)
    assert contexts == [["alpha text", "beta text"], ["gamma text"]]
