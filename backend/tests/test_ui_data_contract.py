"""The data the workspace UI reads: per-source relevance, the latency trend and the redacted trace view."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app.api import metrics as metrics_api
from app.api.traces import SAFE_SPAN_LABELS, redact_trace
from app.models.schemas import (
    EvaluationMetrics, ExecutionMode, RetrievedChunk, Trace, TraceSpan,
)
from app.services.generation.generation_service import _round_relevance
from app.services.reranking.reranker_service import LLMReranker

DAY = 86400


def _chunk(chunk_id: str) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id, document_id="doc_1", collection_id="col_1", page_number=1, text=chunk_id, score=0.0,
    )


# ── Source relevance ──────────────────────────────────────────────────────────

def test_reranker_records_the_score_as_relevance():
    chunks = [_chunk("A"), _chunk("B")]
    reranker = LLMReranker(score_fn=lambda q, cs: [0.25, 0.8], settings=SimpleNamespace(rerank_min_score=0.0))
    out = reranker.rerank("q", chunks)
    assert {c.chunk_id: c.relevance for c in out} == {"A": pytest.approx(0.25), "B": pytest.approx(0.8)}


def test_relevance_is_rounded_for_display_and_absent_stays_absent():
    assert _round_relevance(0.87654) == 0.877
    assert _round_relevance(None) is None


# ── Redacted trace view ───────────────────────────────────────────────────────

def _trace_with_span_data(data: dict) -> Trace:
    return Trace(
        trace_id="trace_x", query="what is the secret", collection_id="col_1", mode=list(ExecutionMode)[0],
        spans={"retrieval": TraceSpan(name="retrieval", start_ts=1.0, end_ts=2.0, data=data)},
    )


def test_owner_view_keeps_strategy_labels_and_numbers_but_not_text():
    trace = _trace_with_span_data({
        "strategy": "hybrid_rrf", "query_class": "factual", "candidates": 12, "answer_text": "secret passage",
        "filters": "tenant=acme", "scores": [0.1],
    })
    data = redact_trace(trace, keep_text=True).spans["retrieval"].data
    assert data["strategy"] == "hybrid_rrf" and data["query_class"] == "factual" and data["candidates"] == 12
    assert "answer_text" not in data and "filters" not in data and "scores" not in data


def test_a_label_over_64_characters_is_dropped():
    data = redact_trace(_trace_with_span_data({"strategy": "x" * 65}), keep_text=True).spans["retrieval"].data
    assert "strategy" not in data


def test_the_whitelist_only_names_strategies():
    assert "answer" not in SAFE_SPAN_LABELS and "query" not in SAFE_SPAN_LABELS and "prompt" not in SAFE_SPAN_LABELS


# ── Latency trend ─────────────────────────────────────────────────────────────

def _evaluated(trace_id: str, age_days: float, eval_seconds: float) -> Trace:
    created = time.time() - age_days * DAY
    return Trace(
        trace_id=trace_id, query="q", collection_id="col_1", created_at=created,
        mode=list(ExecutionMode)[0], blocked=False,
        metrics=EvaluationMetrics(context_precision=1, context_recall=1, faithfulness=1, answer_relevance=1),
        spans={"evaluation": TraceSpan(name="evaluation", start_ts=created, end_ts=created + eval_seconds)},
    )


def _summary(monkeypatch, traces):
    monkeypatch.setattr(metrics_api, "tenant_scope", lambda identity: None)
    monkeypatch.setattr(metrics_api, "readable_collection_ids", lambda store, identity: None)
    store = SimpleNamespace(count_documents_by_status=lambda tenant_id=None: {}, chunk_stats=lambda ids: (0, 0.0))
    observability = SimpleNamespace(list_traces=lambda **kw: traces)
    return metrics_api.metrics_summary(
        limit=200, collection_id=None, observability=observability, store=store, identity=SimpleNamespace(),
    )


def test_trend_compares_the_last_seven_days_with_the_seven_before(monkeypatch):
    s = _summary(monkeypatch, [
        _evaluated("now", 1, 1.0),
        _evaluated("prior", 10, 2.0),
        _evaluated("old", 30, 9.0),  # outside both windows
    ])
    assert s.trend_window_days == 7
    assert s.p90_evaluation_ms_recent == pytest.approx(1000, abs=1)
    assert s.p90_evaluation_ms_previous == pytest.approx(2000, abs=1)
    assert s.p95_evaluation_ms_recent == pytest.approx(1000, abs=1)
    assert s.p95_evaluation_ms_previous == pytest.approx(2000, abs=1)


def test_trend_is_empty_when_a_window_has_no_evaluated_answers(monkeypatch):
    s = _summary(monkeypatch, [_evaluated("now", 1, 1.0)])
    assert s.p90_evaluation_ms_recent == pytest.approx(1000, abs=1)
    assert s.p90_evaluation_ms_previous is None
