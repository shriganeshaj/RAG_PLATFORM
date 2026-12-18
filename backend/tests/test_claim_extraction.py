"""Tests for ClaimExtractor (app.services.claims.claim_extractor)."""
from __future__ import annotations

from types import SimpleNamespace

from app.models.schemas import Claim
from app.services.claims import claim_extractor as extractor_mod
from app.services.claims.claim_extractor import ClaimExtractor


def _settings(**overrides):
    base = dict(max_claims=20, verification_temperature=0.0)
    base.update(overrides)
    return SimpleNamespace(**base)


def test_extract_empty_answer_returns_no_claims():
    assert ClaimExtractor(settings=_settings()).extract("q", "") == []
    assert ClaimExtractor(settings=_settings()).extract("q", "   ") == []


def test_extract_fallback_sentinel_returns_no_claims():
    out = ClaimExtractor(settings=_settings()).extract(
        "q", "I don't know based on the available information.",
    )
    assert out == []


def test_extract_parses_claims(monkeypatch):
    monkeypatch.setattr(
        extractor_mod, "chat_completion",
        lambda messages, **kw: (
            '{"claims": ['
            '{"claim_id": "C1", "text": "Revenue was 100 crore in Q1."},'
            '{"claim_id": "C2", "text": "Revenue was 120 crore in Q2."}'
            ']}'
        ),
    )
    claims = ClaimExtractor(settings=_settings()).extract("how did revenue change?", "Revenue grew [1][2].")
    assert claims == [
        Claim(claim_id="C1", text="Revenue was 100 crore in Q1."),
        Claim(claim_id="C2", text="Revenue was 120 crore in Q2."),
    ]


def test_extract_skips_blank_claim_text(monkeypatch):
    monkeypatch.setattr(
        extractor_mod, "chat_completion",
        lambda messages, **kw: '{"claims": [{"claim_id": "C1", "text": ""}, {"claim_id": "C2", "text": "Real claim."}]}',
    )
    claims = ClaimExtractor(settings=_settings()).extract("q", "answer")
    assert len(claims) == 1
    assert claims[0].text == "Real claim."


def test_extract_caps_to_max_claims(monkeypatch):
    many = ",".join(f'{{"claim_id": "C{i}", "text": "claim {i}"}}' for i in range(10))
    monkeypatch.setattr(extractor_mod, "chat_completion", lambda messages, **kw: f'{{"claims": [{many}]}}')
    claims = ClaimExtractor(settings=_settings(max_claims=3)).extract("q", "answer")
    assert len(claims) == 3


def test_extract_on_malformed_json_falls_back_to_whole_answer(monkeypatch):
    monkeypatch.setattr(extractor_mod, "chat_completion", lambda messages, **kw: "not json")
    claims = ClaimExtractor(settings=_settings()).extract("q", "The answer text.")
    assert claims == [Claim(claim_id="C1", text="The answer text.")]


def test_extract_on_llm_exception_falls_back_to_whole_answer(monkeypatch):
    def boom(messages, **kw):
        raise RuntimeError("down")

    monkeypatch.setattr(extractor_mod, "chat_completion", boom)
    claims = ClaimExtractor(settings=_settings()).extract("q", "The answer text.")
    assert claims == [Claim(claim_id="C1", text="The answer text.")]
