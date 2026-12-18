"""
Builds the GroundingInfo summary attached to ChatResponse.grounding. A pure
function, not a class, so both orchestrators — the LangGraph node
(workflow/nodes.py's align_citations_node) and the linear chat.py path — call
the exact same logic rather than each computing claim-support statistics by
hand (see Section 18 of the upgrade spec: linear/LangGraph parity).
"""
from __future__ import annotations

from typing import Optional

from app.models.schemas import (
    CitationMapping,
    ClaimVerification,
    EvidenceItem,
    GroundingInfo,
    SupportType,
    TaskType,
)


def build_grounding_info(
    verifications: list[ClaimVerification],
    evidence: list[EvidenceItem],
    task_type: Optional[TaskType],
    repair_attempts: int,
    generation_prompt_version: str = "",
    claim_verifier_prompt_version: str = "",
    citation_mappings: Optional[list[CitationMapping]] = None,
    answer: Optional[str] = None,
) -> GroundingInfo:
    claim_count = len(verifications)
    supported = sum(1 for v in verifications if v.supported)
    unsupported = sum(1 for v in verifications if v.support_type == SupportType.UNSUPPORTED)
    contradicted = sum(1 for v in verifications if v.support_type == SupportType.CONTRADICTED)
    derived = sum(1 for v in verifications if v.support_type == SupportType.DERIVED)
    support_rate = (supported / claim_count) if claim_count else None
    verified = claim_count == 0 or supported == claim_count

    failure_reason: Optional[str] = None
    # Zero claims is "nothing was checked", not "nothing is wrong". A greeting or
    # an "I don't know" legitimately has none; an answer that asserts figures and
    # facts and yielded no claims was never verified, and must not say it was.
    if claim_count == 0 and answer is not None:
        from app.services.claims.validation import _is_substantive

        if _is_substantive(answer):
            verified = False
            failure_reason = "no_checkable_claims"
    if not evidence:
        failure_reason = "no_relevant_evidence"
    elif not verified:
        if contradicted:
            failure_reason = "contradictory_evidence"
        elif unsupported:
            failure_reason = "insufficient_evidence"

    return GroundingInfo(
        verified=verified,
        task_type=task_type,
        claim_count=claim_count,
        supported_claim_count=supported,
        unsupported_claim_count=unsupported,
        contradicted_claim_count=contradicted,
        derived_claim_count=derived,
        claim_support_rate=support_rate,
        repair_attempts=repair_attempts,
        claims=verifications,
        evidence=evidence,
        failure_reason=failure_reason,
        generation_prompt_version=generation_prompt_version,
        claim_verifier_prompt_version=claim_verifier_prompt_version,
        citation_mappings=citation_mappings or [],
    )
