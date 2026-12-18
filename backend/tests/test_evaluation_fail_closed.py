"""
Tests for the evaluation fail-closed fix (Section 14 of the grounded-
synthesis upgrade): a judge-call failure must surface as
EvaluationMetrics.evaluation_status=="failed" with a real failing score
(0.0), never a fabricated neutral 0.5 that happens to pass the MCP gate's
default threshold — and MCPService must block on that status by default.
"""
from __future__ import annotations

from app.models.schemas import EvaluationMetrics, MCPDecisionResult, MCPThresholds
from app.services.evaluation import evaluation_service as eval_mod
from app.services.evaluation.evaluation_service import EvaluationJudgeError, EvaluationService, _judge_json
from app.services.mcp.mcp_service import MCPService
from tests.conftest import make_chunk


def test_judge_json_raises_on_missing_json(monkeypatch):
    monkeypatch.setattr(eval_mod, "chat_completion", lambda messages, **kw: "not json at all")
    try:
        _judge_json("prompt")
        assert False, "expected EvaluationJudgeError"
    except EvaluationJudgeError:
        pass


def test_judge_json_raises_on_malformed_json(monkeypatch):
    monkeypatch.setattr(eval_mod, "chat_completion", lambda messages, **kw: "{not: valid, json}")
    try:
        _judge_json("prompt")
        assert False, "expected EvaluationJudgeError"
    except EvaluationJudgeError:
        pass


def test_judge_json_raises_on_llm_call_failure(monkeypatch):
    def boom(messages, **kw):
        raise RuntimeError("endpoint down")

    monkeypatch.setattr(eval_mod, "chat_completion", boom)
    try:
        _judge_json("prompt")
        assert False, "expected EvaluationJudgeError"
    except EvaluationJudgeError:
        pass


def test_judge_json_returns_dict_on_success(monkeypatch):
    monkeypatch.setattr(eval_mod, "chat_completion", lambda messages, **kw: '{"recall_score": 0.7}')
    assert _judge_json("prompt") == {"recall_score": 0.7}


def test_evaluate_marks_failed_status_on_judge_failure(monkeypatch):
    monkeypatch.setattr(eval_mod, "chat_completion", lambda messages, **kw: "not json")
    chunks = [make_chunk("c1", 0.9, text="some context")]
    metrics = EvaluationService().evaluate("q", chunks, "an answer")
    assert metrics.evaluation_status == "failed"
    assert metrics.evaluation_error
    # Failing values are 0.0 — unmistakably failing, never the old neutral 0.5.
    assert metrics.context_precision == 0.0
    assert metrics.faithfulness == 0.0
    assert metrics.context_recall == 0.0
    assert metrics.answer_relevance == 0.0


def test_evaluate_ranking_no_longer_defaults_all_relevant_on_failure(monkeypatch):
    """The old bug: a missing relevance_array silently became
    [True] * len(chunks), fabricating perfect context_precision on a judge
    failure. Now it's a tracked failure with 0.0, not a fake pass."""
    monkeypatch.setattr(eval_mod, "chat_completion", lambda messages, **kw: '{"not_relevance_array": []}')
    chunks = [make_chunk("c1", 0.9), make_chunk("c2", 0.9)]
    metrics = EvaluationService().evaluate("q", chunks, "an answer")
    assert metrics.evaluation_status == "failed"
    assert metrics.context_precision == 0.0
    assert metrics.hit_rate == 0.0


def test_evaluate_succeeds_normally_when_all_judges_parse(monkeypatch):
    def fake_chat(messages, **kw):
        prompt = messages[-1]["content"]
        if "relevance_array" in prompt:
            return '{"relevance_array": [true]}'
        if "recall_score" in prompt:
            return '{"recall_score": 0.8}'
        if "supported_claims" in prompt:
            return '{"supported_claims": 2, "total_claims": 2}'
        if "relevance_score" in prompt:
            return '{"relevance_score": 0.9}'
        return '{}'

    monkeypatch.setattr(eval_mod, "chat_completion", fake_chat)
    metrics = EvaluationService().evaluate("q", [make_chunk("c1", 0.9)], "an answer")
    assert metrics.evaluation_status == "ok"
    assert metrics.evaluation_error is None
    assert metrics.faithfulness == 1.0
    assert metrics.context_recall == 0.8


def test_faithfulness_zero_total_claims_is_genuinely_faithful_not_a_failure(monkeypatch):
    """total_claims == 0 is a real judge answer (no checkable claims), not a
    parse failure — must not be conflated with evaluation_status=='failed'."""
    monkeypatch.setattr(eval_mod, "chat_completion", lambda messages, **kw: '{"supported_claims": 0, "total_claims": 0}')
    score = EvaluationService()._faithfulness([make_chunk("c1", 0.9)], "hi there")
    assert score == 1.0


def test_mcp_blocks_by_default_on_evaluation_failed():
    mcp = MCPService(MCPThresholds(context_precision_min=0.0, faithfulness_min=0.5))
    metrics = EvaluationMetrics(
        context_precision=0.0, context_recall=0.0, faithfulness=0.0, answer_relevance=0.0,
        evaluation_status="failed", evaluation_error="faithfulness: judge response contained no JSON object",
    )
    decision = mcp.decide(metrics)
    assert decision.allow is False
    assert decision.reason == "evaluation_failed"


def test_mcp_allows_ok_status_through_normal_thresholds():
    mcp = MCPService(MCPThresholds(context_precision_min=0.0, faithfulness_min=0.5))
    metrics = EvaluationMetrics(
        context_precision=0.9, context_recall=0.9, faithfulness=0.9, answer_relevance=0.9,
        evaluation_status="ok",
    )
    decision = mcp.decide(metrics)
    assert decision.allow is True
    assert decision.reason == "passed_thresholds"


def test_mcp_fail_open_restorable_via_settings_flag():
    from types import SimpleNamespace
    settings = SimpleNamespace(evaluation_fail_closed=False)
    mcp = MCPService(MCPThresholds(context_precision_min=0.0, faithfulness_min=0.5), settings=settings)
    metrics = EvaluationMetrics(
        context_precision=0.0, context_recall=0.0, faithfulness=0.0, answer_relevance=0.0,
        evaluation_status="failed",
    )
    decision = mcp.decide(metrics)
    # With fail_closed disabled, faithfulness=0.0 is genuinely < 0.5 -> still
    # blocks, but for the ordinary threshold reason, not evaluation_failed.
    assert decision.allow is False
    assert decision.reason == "low_faithfulness"


def test_ragas_service_marks_failed_on_nan_metrics(monkeypatch):
    from app.services.evaluation import ragas_eval as ragas_mod

    svc = ragas_mod.RagasEvaluationService()
    monkeypatch.setattr(
        svc._inhouse, "evaluate_ranking",
        lambda q, chunks: {"context_precision": 0.5, "hit_rate": 1.0, "mrr": 1.0, "ndcg": 1.0},
    )
    monkeypatch.setattr(
        ragas_mod, "run_ragas_single",
        lambda *a, **kw: {"faithfulness": float("nan"), "answer_relevancy": 0.8},
    )
    metrics = svc.evaluate("q", [make_chunk("c1", 0.9)], "an answer")
    assert metrics.evaluation_status == "failed"
    assert metrics.faithfulness == 0.0  # NaN -> 0.0, not the old 0.5 default
