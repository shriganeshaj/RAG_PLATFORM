"""Tests for ClaimVerifier (app.services.claims.claim_verifier)."""
from __future__ import annotations

from types import SimpleNamespace

from app.models.schemas import Claim, ClaimVerification, EvidenceItem, NodeType, SupportType
from app.services.claims import claim_verifier as verifier_mod
from app.services.claims.claim_verifier import ClaimVerifier


def _settings(**overrides):
    base = dict(claim_verification_threshold=0.5, verification_temperature=0.0)
    base.update(overrides)
    return SimpleNamespace(**base)


def _ev(eid, content) -> EvidenceItem:
    return EvidenceItem(
        evidence_id=eid, chunk_id=f"chunk_{eid}", document_id="doc_1", page_number=1,
        node_type=NodeType.TEXT, content=content, source_type="text",
    )


def test_verify_no_evidence_marks_all_unsupported():
    claims = [Claim(claim_id="C1", text="Revenue grew.")]
    out = ClaimVerifier(settings=_settings()).verify(claims, [])
    assert out[0].supported is False
    assert out[0].support_type == SupportType.UNSUPPORTED
    assert out[0].confidence == 1.0


def test_verify_no_claims_returns_empty():
    assert ClaimVerifier(settings=_settings()).verify([], [_ev("E1", "x")]) == []


def test_verify_direct_support_passes_through():
    claims = [Claim(claim_id="C1", text="Revenue was 100 crore.")]
    evidence = [_ev("E1", "Revenue was 100 crore in Q1.")]

    def fake_verify(claims_, evidence_):
        return [ClaimVerification(
            claim_id="C1", supported=True, support_type=SupportType.DIRECT,
            evidence_ids=["E1"], confidence=0.95,
        )]

    out = ClaimVerifier(verify_fn=fake_verify, settings=_settings()).verify(claims, evidence)
    assert out[0].supported is True
    assert out[0].evidence_ids == ["E1"]


def test_verify_contradicted_is_never_supported_even_if_judge_said_supported_true():
    """Defense in depth: a 'contradicted' verdict can never count as
    supported, regardless of the raw JSON's own `supported` field."""
    claims = [Claim(claim_id="C1", text="Revenue was 100 crore.")]
    evidence = [_ev("E1", "Revenue was 100 crore."), _ev("E2", "Revenue was 110 crore.")]

    def fake_verify(claims_, evidence_):
        return [ClaimVerification(
            claim_id="C1", supported=True, support_type=SupportType.CONTRADICTED,  # inconsistent on purpose
            evidence_ids=["E1", "E2"], confidence=0.9,
        )]

    out = ClaimVerifier(verify_fn=fake_verify, settings=_settings()).verify(claims, evidence)
    assert out[0].supported is False
    assert out[0].support_type == SupportType.CONTRADICTED


def test_verify_unsupported_never_counts_as_supported():
    claims = [Claim(claim_id="C1", text="Made up fact.")]
    evidence = [_ev("E1", "Unrelated content.")]

    def fake_verify(claims_, evidence_):
        return [ClaimVerification(
            claim_id="C1", supported=True, support_type=SupportType.UNSUPPORTED,
            evidence_ids=[], confidence=0.9,
        )]

    out = ClaimVerifier(verify_fn=fake_verify, settings=_settings()).verify(claims, evidence)
    assert out[0].supported is False


def test_verify_filters_evidence_ids_not_in_the_evidence_set():
    """No fake citations: an id the judge names that isn't in the actual
    evidence set must never survive into the result."""
    claims = [Claim(claim_id="C1", text="Revenue was 100 crore.")]
    evidence = [_ev("E1", "Revenue was 100 crore.")]

    def fake_verify(claims_, evidence_):
        return [ClaimVerification(
            claim_id="C1", supported=True, support_type=SupportType.DIRECT,
            evidence_ids=["E1", "E99"], confidence=0.9,  # E99 does not exist
        )]

    out = ClaimVerifier(verify_fn=fake_verify, settings=_settings()).verify(claims, evidence)
    assert out[0].evidence_ids == ["E1"]
    assert out[0].supported is True


def test_verify_below_threshold_confidence_marks_unsupported():
    claims = [Claim(claim_id="C1", text="Revenue was 100 crore.")]
    evidence = [_ev("E1", "Revenue was probably around 100 crore.")]

    def fake_verify(claims_, evidence_):
        return [ClaimVerification(
            claim_id="C1", supported=True, support_type=SupportType.ENTAILED,
            evidence_ids=["E1"], confidence=0.2,  # below the 0.5 threshold
        )]

    out = ClaimVerifier(verify_fn=fake_verify, settings=_settings(claim_verification_threshold=0.5)).verify(claims, evidence)
    assert out[0].supported is False


def test_verify_derived_claim_confirmed_by_deterministic_engine_raises_confidence():
    """Phase 2 §9: a claim whose stated number the deterministic engine can
    actually CONFIRM (not just fail-to-disprove) is real positive evidence
    — confidence is raised, not left untouched as the old corroboration-
    only check did."""
    claims = [Claim(claim_id="C1", text="Revenue grew by 20%.")]
    evidence = [_ev("E1", "Q1 revenue was 100 crore."), _ev("E2", "Q2 revenue was 120 crore.")]

    def fake_verify(claims_, evidence_):
        return [ClaimVerification(
            claim_id="C1", supported=True, support_type=SupportType.DERIVED,
            evidence_ids=["E1", "E2"], confidence=0.6,
        )]

    out = ClaimVerifier(verify_fn=fake_verify, settings=_settings()).verify(claims, evidence)
    assert out[0].supported is True
    assert out[0].support_type == SupportType.DERIVED
    assert out[0].confidence >= 0.95
    assert out[0].calculation is not None
    assert out[0].calculation.result == 20.0


def test_verify_derived_claim_contradicted_by_deterministic_engine_overrides_judge():
    """Phase 2 §9: 'never trust LLM numbers blindly' — when the deterministic
    engine computes a DIFFERENT number than the claim states, the claim is
    forced to CONTRADICTED regardless of what the judge said, so it can
    never count as supported and the repair loop (when enabled) rewrites
    the wrong number."""
    claims = [Claim(claim_id="C1", text="Revenue grew by 47%.")]  # arithmetically wrong claim
    evidence = [_ev("E1", "Q1 revenue was 100 crore."), _ev("E2", "Q2 revenue was 120 crore.")]

    def fake_verify(claims_, evidence_):
        return [ClaimVerification(
            claim_id="C1", supported=True, support_type=SupportType.DERIVED,
            evidence_ids=["E1", "E2"], confidence=0.9,
        )]

    out = ClaimVerifier(verify_fn=fake_verify, settings=_settings()).verify(claims, evidence)
    assert out[0].supported is False
    assert out[0].support_type == SupportType.CONTRADICTED
    assert out[0].calculation is not None
    assert out[0].calculation.result == 20.0
    assert "47" in out[0].note and "20.0" in out[0].note


def test_verify_derived_claim_falls_back_to_soft_corroboration_when_engine_cannot_resolve():
    """When the deterministic engine can't resolve the operation/operands
    (here: no calculation keyword in the claim text at all, so
    detect_operation returns None), the ORIGINAL soft corroboration check
    still runs as a downgrade-only signal — this must keep working exactly
    as it did before deterministic calculation existed."""
    claims = [Claim(claim_id="C1", text="The reported figure is 220.")]  # no operation keyword
    evidence = [_ev("E1", "Q1 revenue was 100 crore."), _ev("E2", "Q2 revenue was 120 crore.")]

    def fake_verify(claims_, evidence_):
        return [ClaimVerification(
            claim_id="C1", supported=True, support_type=SupportType.DERIVED,
            evidence_ids=["E1", "E2"], confidence=0.9,
        )]

    out = ClaimVerifier(verify_fn=fake_verify, settings=_settings()).verify(claims, evidence)
    # 100 + 120 = 220 corroborates via the old sum check even without a
    # detected operation keyword, so confidence stays untouched.
    assert out[0].confidence == 0.9
    assert out[0].calculation is None


def test_verify_missing_claim_in_judge_response_is_ambiguous():
    claims = [Claim(claim_id="C1", text="a"), Claim(claim_id="C2", text="b")]
    evidence = [_ev("E1", "x")]

    def fake_verify(claims_, evidence_):
        return [ClaimVerification(claim_id="C1", supported=True, support_type=SupportType.DIRECT, evidence_ids=["E1"], confidence=0.9)]

    out = ClaimVerifier(verify_fn=fake_verify, settings=_settings()).verify(claims, evidence)
    by_id = {v.claim_id: v for v in out}
    assert by_id["C2"].support_type == SupportType.AMBIGUOUS
    assert by_id["C2"].supported is False


def test_verify_on_judge_exception_marks_all_ambiguous_not_supported():
    claims = [Claim(claim_id="C1", text="a")]
    evidence = [_ev("E1", "x")]

    def boom(claims_, evidence_):
        raise RuntimeError("endpoint down")

    out = ClaimVerifier(verify_fn=boom, settings=_settings()).verify(claims, evidence)
    assert out[0].supported is False
    assert out[0].support_type == SupportType.AMBIGUOUS


def test_llm_verify_parses_real_json_response(monkeypatch):
    claims = [Claim(claim_id="C1", text="Revenue was 100 crore.")]
    evidence = [_ev("E1", "Revenue was 100 crore in Q1.")]

    monkeypatch.setattr(
        verifier_mod, "chat_completion",
        lambda messages, **kw: (
            '{"verifications": [{"claim_id": "C1", "supported": true, "support_type": "direct", '
            '"evidence_ids": ["E1"], "confidence": 0.98, "note": ""}]}'
        ),
    )
    out = ClaimVerifier(settings=_settings()).verify(claims, evidence)
    assert out[0].supported is True
    assert out[0].support_type == SupportType.DIRECT
    assert out[0].evidence_ids == ["E1"]
