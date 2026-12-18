"""Regression for the evaluation-latency fix: the 4-5 judge calls inside
EvaluationService.evaluate() (ranking, context_recall, faithfulness,
answer_relevance, answer_correctness) are independent — none reads
another's output — so they now run concurrently on a thread pool instead
of one after another. Live measurement before this fix: evaluation_ms was
consistently 3.8-5.2s across three varied real queries against the same
collection, roughly the sum of ~4 judge calls at ~1-1.5s network round-trip
each. This proves the parallelism is real (wall-clock bounded by the
slowest call, not the sum) and that every existing failure-handling
guarantee (test_evaluation_fail_closed.py) still holds under concurrency.
"""
from __future__ import annotations

import time

from app.services.evaluation import evaluation_service as eval_mod
from app.services.evaluation.evaluation_service import EvaluationService
from tests.conftest import make_chunk

_DELAY = 0.15


def _slow_fake_chat(delay: float = _DELAY):
    def fake_chat(messages, **kw):
        time.sleep(delay)
        prompt = messages[-1]["content"]
        if "relevance_array" in prompt:
            return '{"relevance_array": [true]}'
        if "recall_score" in prompt:
            return '{"recall_score": 0.8}'
        if "supported_claims" in prompt:
            return '{"supported_claims": 2, "total_claims": 2}'
        if "relevance_score" in prompt:
            return '{"relevance_score": 0.9}'
        if "correctness_score" in prompt:
            return '{"correctness_score": 0.7}'
        return "{}"
    return fake_chat


def test_evaluate_runs_four_judge_calls_concurrently_not_sequentially(monkeypatch):
    """4 jobs (no ground_truth) at _DELAY each: sequential would take
    >= 4 * _DELAY = 0.6s; concurrent should take roughly 1 * _DELAY."""
    monkeypatch.setattr(eval_mod, "chat_completion", _slow_fake_chat())
    chunks = [make_chunk("c1", 0.9, text="some context")]

    t0 = time.perf_counter()
    metrics = EvaluationService().evaluate("q", chunks, "an answer")
    elapsed = time.perf_counter() - t0

    assert metrics.evaluation_status == "ok"
    assert elapsed < _DELAY * 2.5, f"took {elapsed:.3f}s — judge calls do not appear parallelized"
    assert elapsed >= _DELAY, "faster than one judge call's own delay — the fake wasn't actually invoked"


def test_evaluate_with_ground_truth_parallelizes_all_five_calls(monkeypatch):
    monkeypatch.setattr(eval_mod, "chat_completion", _slow_fake_chat())
    chunks = [make_chunk("c1", 0.9, text="some context")]

    t0 = time.perf_counter()
    metrics = EvaluationService().evaluate("q", chunks, "an answer", ground_truth="expected answer")
    elapsed = time.perf_counter() - t0

    assert metrics.answer_correctness is not None
    assert elapsed < _DELAY * 3, f"took {elapsed:.3f}s for 5 jobs — not parallelized"


def test_evaluate_failure_message_order_is_deterministic_regardless_of_completion_order(monkeypatch):
    """Force DIFFERENT per-call delays so threads finish out of submission
    order, then confirm the failure list still reads
    ranking -> context_recall -> faithfulness -> answer_relevance in that
    fixed order (matching the old sequential code's message ordering),
    not whichever thread happened to finish first."""
    # Every judge call fails (malformed JSON), with staggered delays so the
    # LAST-submitted job (answer_relevance) finishes FIRST.
    delays = {
        "relevance_array": 0.20,   # ranking - submitted first, finishes last
        "recall_score": 0.15,      # context_recall
        "supported_claims": 0.10,  # faithfulness
        "relevance_score": 0.02,   # answer_relevance - submitted last, finishes first
    }

    def fake_chat(messages, **kw):
        prompt = messages[-1]["content"]
        for marker, delay in delays.items():
            if marker in prompt:
                time.sleep(delay)
                break
        return "not valid json"  # every judge call fails to parse

    monkeypatch.setattr(eval_mod, "chat_completion", fake_chat)
    metrics = EvaluationService().evaluate("q", [make_chunk("c1", 0.9)], "an answer")

    assert metrics.evaluation_status == "failed"
    names_in_order = [part.split(":")[0] for part in metrics.evaluation_error.split("; ")]
    assert names_in_order == ["ranking", "context_recall", "faithfulness", "answer_relevance"]


def test_evaluate_reports_per_judge_call_timing(monkeypatch):
    """judge_latency_ms surfaces WHICH judge call was slow, previously
    invisible inside the aggregate evaluation_ms once calls run
    concurrently (a controlled live measurement found faithfulness taking
    ~4x longer than the other three judges — this is what would show it)."""
    delays = {"relevance_array": 0.05, "recall_score": 0.05, "supported_claims": 0.20, "relevance_score": 0.05}

    def fake_chat(messages, **kw):
        prompt = messages[-1]["content"]
        for marker, delay in delays.items():
            if marker in prompt:
                time.sleep(delay)
                break
        if "relevance_array" in prompt:
            return '{"relevance_array": [true]}'
        if "recall_score" in prompt:
            return '{"recall_score": 0.8}'
        if "supported_claims" in prompt:
            return '{"supported_claims": 2, "total_claims": 2}'
        if "relevance_score" in prompt:
            return '{"relevance_score": 0.9}'
        return "{}"

    monkeypatch.setattr(eval_mod, "chat_completion", fake_chat)
    metrics = EvaluationService().evaluate("q", [make_chunk("c1", 0.9)], "an answer")

    assert set(metrics.judge_latency_ms.keys()) == {"ranking", "context_recall", "faithfulness", "answer_relevance"}
    # faithfulness was made deliberately ~4x slower than the others.
    assert metrics.judge_latency_ms["faithfulness"] > metrics.judge_latency_ms["ranking"] * 2
    assert metrics.judge_latency_ms["faithfulness"] > metrics.judge_latency_ms["context_recall"] * 2
    assert metrics.judge_latency_ms["faithfulness"] > metrics.judge_latency_ms["answer_relevance"] * 2


def test_evaluate_one_judge_failing_does_not_affect_the_others_under_concurrency(monkeypatch):
    """One judge call raising must not corrupt or block the sibling calls
    running concurrently on other threads."""
    def fake_chat(messages, **kw):
        prompt = messages[-1]["content"]
        if "recall_score" in prompt:
            raise RuntimeError("simulated transient failure")
        if "relevance_array" in prompt:
            return '{"relevance_array": [true]}'
        if "supported_claims" in prompt:
            return '{"supported_claims": 2, "total_claims": 2}'
        if "relevance_score" in prompt:
            return '{"relevance_score": 0.9}'
        return "{}"

    monkeypatch.setattr(eval_mod, "chat_completion", fake_chat)
    metrics = EvaluationService().evaluate("q", [make_chunk("c1", 0.9)], "an answer")

    assert metrics.evaluation_status == "failed"
    assert "context_recall" in metrics.evaluation_error
    assert metrics.context_recall == 0.0
    # The other three judges succeeded despite context_recall's thread failing.
    assert metrics.context_precision == 1.0
    assert metrics.faithfulness == 1.0
    assert metrics.answer_relevance == 0.9
