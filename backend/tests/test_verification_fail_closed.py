"""Phase 8: an answer is never reported verified when verification was skipped, timed out, failed,
or came back malformed. Every one of those must read as UNVERIFIED (unsupported / ambiguous), and
the grounding verdict must follow."""
from __future__ import annotations

import pytest

from app.models.schemas import Claim, EvidenceItem, NodeType, SupportType
from app.services.claims.claim_verifier import ClaimVerifier
from app.services.claims.grounding import build_grounding_info

ANSWER = "MLOps automates the delivery of machine learning models. It reduces deployment time by 40%."


def _evidence():
    return [EvidenceItem(evidence_id="E1", chunk_id="c1", document_id="d1", page_number=1,
                         node_type=NodeType.TEXT, content="MLOps automates ML delivery.")]


def _claims():
    return [Claim(claim_id="C1", text="MLOps automates delivery."), Claim(claim_id="C2", text="It cuts time by 40%.")]


def _verify(verify_fn):
    from types import SimpleNamespace
    return ClaimVerifier(verify_fn=verify_fn, settings=SimpleNamespace(
        claim_verification_threshold=0.5, claim_verify_batch_size=0, verification_temperature=0.0,
    )).verify(_claims(), _evidence())


def _boom(*_a):
    raise TimeoutError("verifier timed out")


@pytest.mark.parametrize("name,fn", [
    ("timeout", _boom),
    ("malformed json", lambda c, e: (_ for _ in ()).throw(ValueError("no JSON object"))),
    ("empty result", lambda c, e: []),
])
def test_a_failed_verifier_never_yields_a_supported_claim(name, fn):
    results = _verify(fn)
    assert len(results) == 2 and not any(v.supported for v in results), name
    assert all(v.support_type in (SupportType.AMBIGUOUS, SupportType.UNSUPPORTED) for v in results)
    info = build_grounding_info(results, _evidence(), None, 0, answer=ANSWER)
    assert info.verified is False


def test_no_evidence_is_unverified():
    results = ClaimVerifier(verify_fn=lambda c, e: [], settings=None).verify(_claims(), [])
    assert not any(v.supported for v in results)


def test_zero_checkable_claims_in_a_substantive_answer_is_not_verified():
    info = build_grounding_info([], _evidence(), None, 0, answer=ANSWER)
    assert info.verified is False and info.failure_reason == "no_checkable_claims"


def test_a_refusal_with_no_claims_is_not_a_failure():
    info = build_grounding_info([], _evidence(), None, 0, answer="I don't know based on the available information.")
    assert info.verified is True


def test_a_failed_extractor_falls_back_to_verifying_the_whole_answer():
    from app.services.claims.claim_extractor import ClaimExtractor
    from types import SimpleNamespace

    extractor = ClaimExtractor(extract_fn=_boom, settings=SimpleNamespace(max_claims=5))
    claims = extractor.extract("q", ANSWER)
    assert [c.text for c in claims] == [ANSWER]
