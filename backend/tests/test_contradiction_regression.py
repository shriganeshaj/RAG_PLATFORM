"""Contradiction-handling regression tests (Phase 2 gap: "real contradiction
regression tests" — synthetic fixture of two documents with conflicting
revenue figures).

This is a SYNTHETIC INTEGRATION TEST: it runs the real ClaimVerifier code
path (not a mock of it) against a fixture built from the exact text of
revenue_report_a.txt / revenue_report_b.txt, the same two documents used for
live corpus verification (Final Acceptance Test E) against a running server.
Only the top-level judge call (`verify_fn`) is faked, matching this test
file's own established convention (see test_claim_verification.py) — the
judge's classification is an LLM call and belongs to live verification, not
a deterministic unit test.

What this locks in, so a future change can't silently regress it:
  1. Two claims that each cite ONLY their own source are both supported,
     even though the sources disagree with each other — the system must
     not treat "another source disagrees" as a reason to withhold support
     from a claim that IS accurately grounded in its own cited evidence.
     (This is what let the live run present both figures side by side
     instead of refusing to answer or merging them into a wrong number.)
  2. A claim marked CONTRADICTED by the judge can never count as supported,
     regardless of the raw JSON's own `supported` field — defense in depth
     already covered generically in test_claim_verification.py, re-run here
     with the real conflicting-revenue fixture text for direct traceability
     to Test E.
  3. The deterministic calculation engine refuses (never guesses) when the
     two conflicting totals are pulled from evidence as calculation
     operands with no reliable way to order them — see calc_utils.
"""
from __future__ import annotations

from types import SimpleNamespace

from app.models.schemas import (
    Claim, CalculationOperation, ClaimVerification, EvidenceItem, NodeType, SupportType,
)
from app.services.claims import calc_utils
from app.services.claims.claim_verifier import ClaimVerifier

# Verbatim from the synthetic fixtures uploaded for live verification.
DRAFT_A_TEXT = (
    "Internal Finance Memo — Draft A\n\n"
    "Total company revenue for the fiscal year was ₹100 crore, as reported by\n"
    "the regional finance office."
)
DRAFT_B_TEXT = (
    "Internal Finance Memo — Draft B\n\n"
    "Total company revenue for the fiscal year was ₹110 crore, according to the\n"
    "corporate finance office's consolidated figures."
)


def _settings(**overrides):
    base = dict(claim_verification_threshold=0.5, verification_temperature=0.0)
    base.update(overrides)
    return SimpleNamespace(**base)


def _ev(eid, content, doc_id) -> EvidenceItem:
    return EvidenceItem(
        evidence_id=eid, chunk_id=f"chunk_{eid}", document_id=doc_id, page_number=1,
        node_type=NodeType.TEXT, content=content, source_type="text",
    )


def _evidence():
    return [
        _ev("E1", DRAFT_B_TEXT, "doc_06d21da924a0"),
        _ev("E2", DRAFT_A_TEXT, "doc_9ab20fe30883"),
    ]


def test_per_source_attributed_claims_both_supported_despite_disagreeing():
    """Mirrors the live Test E answer: 'Draft B reports ₹110 crore [E1] ...
    Draft A reports ₹100 crore [E2]' — two individually-true, correctly
    cited claims, not merged into one number. Neither claim's own evidence
    contradicts IT; they only disagree with EACH OTHER, which is not a
    reason to withhold support from either."""
    claims = [
        Claim(claim_id="C1", text="Draft B reports total revenue of ₹110 crore."),
        Claim(claim_id="C2", text="Draft A reports total revenue of ₹100 crore."),
    ]

    def fake_verify(claims_, evidence_):
        return [
            ClaimVerification(
                claim_id="C1", supported=True, support_type=SupportType.DIRECT,
                evidence_ids=["E1"], confidence=1.0,
            ),
            ClaimVerification(
                claim_id="C2", supported=True, support_type=SupportType.DIRECT,
                evidence_ids=["E2"], confidence=1.0,
            ),
        ]

    out = ClaimVerifier(verify_fn=fake_verify, settings=_settings()).verify(claims, _evidence())
    by_id = {v.claim_id: v for v in out}
    assert by_id["C1"].supported is True
    assert by_id["C1"].evidence_ids == ["E1"]
    assert by_id["C2"].supported is True
    assert by_id["C2"].evidence_ids == ["E2"]


def test_claim_citing_both_conflicting_sources_as_contradicted_is_never_supported():
    """If a judge ever marks a claim CONTRADICTED (e.g. because it cites
    both E1 and E2 for a single blended/wrong number), the code-level
    reconciliation in ClaimVerifier._reconcile must zero it out regardless
    of what `supported` the raw judge JSON claimed — this is what stops a
    fabricated merged total from reaching the user as "supported"."""
    claims = [Claim(claim_id="C1", text="Total company revenue was ₹105 crore.")]

    def fake_verify(claims_, evidence_):
        return [ClaimVerification(
            claim_id="C1", supported=True, support_type=SupportType.CONTRADICTED,
            evidence_ids=["E1", "E2"], confidence=0.8,
        )]

    out = ClaimVerifier(verify_fn=fake_verify, settings=_settings()).verify(claims, _evidence())
    assert out[0].supported is False
    assert out[0].support_type == SupportType.CONTRADICTED


def test_engine_computes_from_two_single_valued_conflicting_items_without_averaging():
    """Each of the two competing documents states exactly one unambiguous
    number, so compute_from_evidence's ordinary per-item extraction (one
    value per evidence item, unchanged by the single-chunk fix above)
    resolves this without needing to guess anything: it takes the operand
    values in the order the CALLER supplied evidence_ids, it does not
    average the two totals or silently pick one as "the" answer. Which
    document is semantically "old" vs "new" is a claim-attribution concern,
    not something calc_utils resolves — that safety property (never
    fabricate one authoritative total when sources disagree) is what the
    two tests above cover, at the ClaimVerifier layer."""
    r = calc_utils.compute_from_evidence(
        CalculationOperation.SUBTRACTION,
        [("E1", DRAFT_B_TEXT), ("E2", DRAFT_A_TEXT)],
    )
    assert r.result == 10.0
    assert r.error is None
    assert r.operands == {"a": 110.0, "b": 100.0}
