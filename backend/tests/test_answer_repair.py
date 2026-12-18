"""Tests for AnswerRepairer (app.services.claims.answer_repairer)."""
from __future__ import annotations

from types import SimpleNamespace

from app.models.schemas import ClaimVerification, EvidenceItem, NodeType, SupportType
from app.services.claims import answer_repairer as repairer_mod
from app.services.claims.answer_repairer import AnswerRepairer


def _settings(**overrides):
    base = dict(verification_temperature=0.0)
    base.update(overrides)
    return SimpleNamespace(**base)


def _ev(eid) -> EvidenceItem:
    return EvidenceItem(
        evidence_id=eid, chunk_id=f"chunk_{eid}", document_id="doc_1", page_number=1,
        node_type=NodeType.TEXT, content="Revenue was 100 crore.", source_type="text",
    )


def _verification(supported=False, support_type=SupportType.UNSUPPORTED):
    return ClaimVerification(
        claim_id="C1", claim_text="Revenue was 500 crore.", supported=supported,
        support_type=support_type, evidence_ids=[], confidence=0.1,
    )


def test_repair_returns_llm_output(monkeypatch):
    monkeypatch.setattr(repairer_mod, "chat_completion", lambda messages, **kw: "Revenue was 100 crore [E1].")
    out = AnswerRepairer(settings=_settings()).repair(
        "q", "Revenue was 500 crore [E1].", [_ev("E1")], [_verification()],
    )
    assert out == "Revenue was 100 crore [E1]."


def test_repair_strips_whitespace():
    def fake_repair_fn(query, answer, evidence, verifications):
        return "  Repaired answer.  "

    out = AnswerRepairer(repair_fn=fake_repair_fn).repair("q", "draft", [_ev("E1")], [_verification()])
    assert out == "Repaired answer."


def test_repair_on_exception_returns_original_draft(monkeypatch):
    monkeypatch.setattr(repairer_mod, "chat_completion", lambda messages, **kw: (_ for _ in ()).throw(RuntimeError("down")))
    original = "Revenue was 500 crore [E1]."
    out = AnswerRepairer(settings=_settings()).repair("q", original, [_ev("E1")], [_verification()])
    assert out == original


def test_repair_on_empty_response_returns_original_draft(monkeypatch):
    monkeypatch.setattr(repairer_mod, "chat_completion", lambda messages, **kw: "   ")
    original = "Revenue was 500 crore [E1]."
    out = AnswerRepairer(settings=_settings()).repair("q", original, [_ev("E1")], [_verification()])
    assert out == original


def test_repair_prompt_includes_verification_report(monkeypatch):
    captured = {}

    def fake_chat(messages, **kw):
        captured["user_prompt"] = messages[-1]["content"]
        return "fixed"

    monkeypatch.setattr(repairer_mod, "chat_completion", fake_chat)
    AnswerRepairer(settings=_settings()).repair(
        "q", "draft", [_ev("E1")],
        [_verification(support_type=SupportType.CONTRADICTED)],
    )
    assert "CONTRADICTED" in captured["user_prompt"]
    assert "Revenue was 500 crore." in captured["user_prompt"]
