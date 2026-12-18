"""The structured answer record and its single verification status (services/response/answer_record.py)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.models.schemas import ClaimVerification, SupportType
from app.services.response.answer_record import build_answer_record, direct_answer, verification_status


def _grounding(verified=True, claims=()):
    return SimpleNamespace(verified=verified, failure_reason=None if verified else "insufficient_evidence", claims=list(claims))


def test_verified_only_when_verification_ran_and_passed():
    assert verification_status(grounding=_grounding(True), claim_verified=True)["status"] == "verified"


@pytest.mark.parametrize("kwargs,expected", [
    ({}, "unverified"),                                                           # verification skipped
    ({"claim_verified": False}, "unverified"),                                    # streamed, not checked
    ({"grounding": _grounding(False)}, "partial"),                                # some claims failed
    ({"grounding": _grounding(True), "manifest": {"status": "partially_grounded"}}, "partial"),
    ({"grounding": _grounding(True), "manifest": {"status": "conflicting_evidence"}}, "conflicting"),
    ({"manifest": {"status": "insufficient_evidence"}}, "insufficient"),
    ({"no_answer_reason": "low_retrieval_relevance"}, "insufficient"),
    ({"no_answer_reason": "unverified_claims"}, "withheld"),
    ({"route": "summary:book"}, "summary"),
])
def test_status_table(kwargs, expected):
    assert verification_status(**kwargs)["status"] == expected


def test_record_carries_claims_missing_evidence_and_conflicts():
    claims = [
        ClaimVerification(claim_id="C1", claim_text="MLOps automates delivery.", supported=True,
                          support_type=SupportType.DIRECT, evidence_ids=["E1"]),
        ClaimVerification(claim_id="C2", claim_text="It cuts time 40%.", supported=False,
                          support_type=SupportType.UNSUPPORTED, evidence_ids=[]),
    ]
    manifest = {"status": "conflicting_evidence", "facts": [
        {"fact_id": "F1", "text": "what is mlops", "status": "supported"},
        {"fact_id": "F2", "text": "cost savings", "status": "unsupported", "reason": "no passage mentions cost"},
        {"fact_id": "F3", "text": "release cadence", "status": "conflicting",
         "conflicting_evidence_ids": ["E1", "E3"], "conflict_values": {"E1": "weekly", "E3": "monthly"}},
    ]}
    rec = build_answer_record(answer="MLOps automates delivery [E1]. It cuts time 40%.",
                              grounding=_grounding(False, claims), manifest=manifest, claim_verified=True)
    assert rec["direct_answer"] == "MLOps automates delivery [E1]."
    assert [(c["id"], c["supported"], c["evidence_ids"]) for c in rec["supporting_claims"]] == [("C1", True, ["E1"]), ("C2", False, [])]
    assert rec["missing_evidence"][0]["fact"] == "cost savings"
    assert rec["conflicts"][0]["values"] == {"E1": "weekly", "E3": "monthly"}
    assert rec["verification"]["status"] == "conflicting"        # conflicts outrank partial support
    assert rec["final_answer"].startswith("MLOps automates")


def test_direct_answer_handles_headings_and_empty_text():
    assert direct_answer("## Summary\nMLOps is X. More.") == "MLOps is X."
    assert direct_answer("") == ""
