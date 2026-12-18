"""Evaluation does not pay twice for the same figure.

* faithfulness is taken from claim verification when that ran on THIS answer (no second LLM pass);
* an identical (judge, prompt, model, inputs) is served from the judge cache, a different one is not;
* a failed / timed-out judge is never cached and never reads as a pass.
"""
from __future__ import annotations

import json

import pytest

from app.core.llm_governor import LLMDeadlineExceeded
from app.models.schemas import GroundingInfo, NodeType, RetrievedChunk
from app.services.evaluation import evaluation_service as ev


def _chunks(n=2, text="alpha beta"):
    return [
        RetrievedChunk(chunk_id=f"c{i}", document_id="d", collection_id="col", page_number=1,
                       text=f"{text} {i}", score=0.5, node_type=NodeType.TEXT)
        for i in range(n)
    ]


REPLY = json.dumps({
    "relevance_array": [True, False], "recall_score": 0.8, "supported_claims": 3, "total_claims": 4,
    "relevance_score": 0.9, "correctness_score": 0.7,
})


@pytest.fixture(autouse=True)
def _fresh_cache():
    ev.get_judge_cache().clear()
    yield
    ev.get_judge_cache().clear()


@pytest.fixture
def calls(monkeypatch):
    seen = []

    def fake(messages, temperature=0.0, max_tokens=300, **kw):
        seen.append(messages[-1]["content"])
        return REPLY

    monkeypatch.setattr(ev, "chat_completion", fake)
    return seen


def _grounding(count=4, rate=0.75, failure=None):
    return GroundingInfo(verified=failure is None, claim_count=count, claim_support_rate=rate,
                         supported_claim_count=int(count * (rate or 0)), failure_reason=failure)


def test_four_judges_run_when_nothing_can_be_reused(calls):
    m = ev.EvaluationService().evaluate("what is x?", _chunks(), "x is y.")
    assert len(calls) == 4
    assert m.evaluation_status == "ok"
    assert set(m.judge_sources.values()) == {"llm_judge"}
    assert m.faithfulness == 0.75                                   # 3 / 4 from the judge's own reply


def test_faithfulness_is_reused_from_claim_verification(calls):
    m = ev.EvaluationService().evaluate("what is x?", _chunks(), "x is y.", grounding=_grounding(4, 0.5))
    assert len(calls) == 3, "the faithfulness judge must not be called again"
    assert m.faithfulness == 0.5
    assert m.judge_sources["faithfulness"] == "claim_verification"
    assert m.metric_basis["faithfulness"] == "claim_verification_support_rate"


@pytest.mark.parametrize("grounding", [
    _grounding(count=0, rate=None),                                  # extractor found nothing: not "faithful"
    _grounding(count=3, rate=None),
    _grounding(count=3, rate=0.9, failure="claim_verification_failed"),
])
def test_unusable_grounding_falls_back_to_the_judge(calls, grounding):
    m = ev.EvaluationService().evaluate("what is x?", _chunks(), "x is y.", grounding=grounding)
    assert len(calls) == 4 and m.judge_sources["faithfulness"] == "llm_judge"


def test_identical_inputs_are_served_from_the_cache(calls):
    svc = ev.EvaluationService()
    svc.evaluate("what is x?", _chunks(), "x is y.")
    assert len(calls) == 4
    m = svc.evaluate("what is x?", _chunks(), "x is y.")
    assert len(calls) == 4, "the second identical evaluation must not call the model"
    assert set(m.judge_sources.values()) == {"cache"}


def test_a_different_answer_or_evidence_is_not_a_cache_hit(calls):
    svc = ev.EvaluationService()
    svc.evaluate("what is x?", _chunks(), "x is y.")
    before = len(calls)
    svc.evaluate("what is x?", _chunks(), "x is z.")                 # answer changed
    # ranking + context_recall depend only on (query, evidence): cached. relevance + faithfulness: fresh.
    assert len(calls) - before == 2
    before = len(calls)
    svc.evaluate("what is x?", _chunks(text="other"), "x is z.")     # evidence changed
    assert len(calls) - before == 3                                  # relevance(query, answer) stays cached


def test_the_cache_key_includes_the_model_and_prompt(monkeypatch, calls):
    svc = ev.EvaluationService()
    svc.evaluate("q", _chunks(), "a")
    n = len(calls)
    monkeypatch.setattr(ev, "current_chat_model", lambda settings: "some-other-model")
    svc.evaluate("q", _chunks(), "a")
    assert len(calls) == n + 4, "a different judge model must never reuse the old verdicts"


def test_cache_can_be_turned_off(monkeypatch, calls):
    class S:
        evaluation_cache_enabled = False
        evaluation_judge_deadline_s = 5
        evaluation_backend = "inhouse"

    monkeypatch.setattr(ev.EvaluationService, "_settings", staticmethod(lambda: S()))
    svc = ev.EvaluationService()
    svc.evaluate("q", _chunks(), "a")
    svc.evaluate("q", _chunks(), "a")
    assert len(calls) == 8


def test_a_judge_that_hits_its_deadline_is_a_failure_and_is_not_cached(monkeypatch):
    def timed_out(messages, **kw):
        raise LLMDeadlineExceeded("judge deadline")

    monkeypatch.setattr(ev, "chat_completion", timed_out)
    svc = ev.EvaluationService()
    m = svc.evaluate("q", _chunks(), "a")
    assert m.evaluation_status == "failed"
    assert m.faithfulness == 0.0 and m.answer_relevance == 0.0       # a failing value, not a fabricated pass
    assert "judge LLM call failed" in (m.evaluation_error or "")
    assert ev.get_judge_cache().hits == 0 and not ev.get_judge_cache()._data


def test_unparseable_judge_output_is_a_failure_and_is_not_cached(monkeypatch):
    monkeypatch.setattr(ev, "chat_completion", lambda messages, **kw: "I think it is fine.")
    m = ev.EvaluationService().evaluate("q", _chunks(), "a")
    assert m.evaluation_status == "failed"
    assert not ev.get_judge_cache()._data
