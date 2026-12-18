from types import SimpleNamespace

from app.services.response import enrichment
from app.services.response.enrichment import generate_followups, should_abstain


def _chunks(*scores):
    return [SimpleNamespace(score=s) for s in scores]


def _settings(**kw):
    base = dict(
        low_relevance_guardrail_enabled=True, min_retrieval_relevance=0.25,
        followup_suggestions_enabled=True, followup_suggestions_count=3,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_abstains_when_no_chunks():
    assert should_abstain([], _settings(), scores_are_calibrated=True) == (True, None)


def test_abstains_below_threshold_when_calibrated():
    abstain, best = should_abstain(_chunks(0.1, 0.2), _settings(), scores_are_calibrated=True)
    assert abstain and best == 0.2


def test_answers_at_or_above_threshold():
    assert should_abstain(_chunks(0.25), _settings(), scores_are_calibrated=True)[0] is False


def test_uncalibrated_scores_never_trigger_threshold():
    # Raw RRF/BM25 scores are on another scale; a low value must not refuse.
    assert should_abstain(_chunks(0.01), _settings(), scores_are_calibrated=False)[0] is False


def test_guardrail_can_be_disabled():
    s = _settings(low_relevance_guardrail_enabled=False)
    assert should_abstain([], s, scores_are_calibrated=True)[0] is False


def test_followups_parsed_and_capped(monkeypatch):
    monkeypatch.setattr(
        enrichment, "chat_completion",
        lambda **kw: '```json\n{"followups": ["a?", " b? ", "c?", "d?"]}\n```',
    )
    assert generate_followups("q", "answer", _settings()) == ["a?", "b?", "c?"]


def test_followups_swallow_errors(monkeypatch):
    def boom(**kw):
        raise RuntimeError("llm down")
    monkeypatch.setattr(enrichment, "chat_completion", boom)
    assert generate_followups("q", "answer", _settings()) == []


def test_followups_skipped_for_empty_answer_or_disabled(monkeypatch):
    monkeypatch.setattr(enrichment, "chat_completion", lambda **kw: '{"followups": ["x"]}')
    assert generate_followups("q", "  ", _settings()) == []
    assert generate_followups("q", "ans", _settings(followup_suggestions_enabled=False)) == []
