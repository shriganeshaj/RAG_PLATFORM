"""
Shared claim-verification + repair sub-pipeline: extract claims from a draft
answer, verify them against the evidence set, repair and re-verify up to
max_repair_attempts times, then align citations and build the GroundingInfo
summary.

A free function (not a class), mirroring retrieval_service.py's
`run_retrieval()` pattern: BOTH orchestrators call the exact same sequence
instead of each hand-coding the loop independently. The LangGraph backend
uses its own node/conditional-edge stretch instead of calling this directly
(workflow/nodes.py's extract_claims/verify_claims/repair_answer/
align_citations) so each stage gets its own observability span per the
existing per-node span convention — but the LOOP CONDITION and the
GroundingInfo assembly are identical (see build_grounding_info), so the two
backends can never silently diverge on WHEN a repair happens or HOW
grounding stats are computed, only on span granularity.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.core.logger import get_logger
from app.models.schemas import AnswerPlan, EvidenceItem, GroundingInfo
from app.services.claims.answer_repairer import AnswerRepairer
from app.services.claims.citation_aligner import CitationAligner
from app.services.claims.claim_extractor import ClaimExtractor
from app.services.claims.claim_verifier import ClaimVerifier
from app.services.claims.grounding import build_grounding_info
from app.services.claims.validation import apply_validation

logger = get_logger(__name__)


@dataclass
class ClaimPipelineResult:
    answer: str
    grounding: GroundingInfo
    repair_attempts: int


def run_claim_verification_pipeline(
    query: str,
    answer: str,
    evidence: list[EvidenceItem],
    answer_plan: Optional[AnswerPlan],
    claim_extractor: ClaimExtractor,
    claim_verifier: ClaimVerifier,
    answer_repairer: AnswerRepairer,
    citation_aligner: CitationAligner,
    max_repair_attempts: int,
    repair_enabled: bool,
    citation_alignment_enabled: bool,
    generation_prompt_version: str = "",
    claim_verifier_prompt_version: str = "",
    settings=None,
    manifest=None,
) -> ClaimPipelineResult:
    repair_attempts = 0
    claims = claim_extractor.extract(query, answer)
    verifications = claim_verifier.verify(claims, evidence)

    while (
        repair_enabled
        and not all(v.supported for v in verifications)
        and repair_attempts < max_repair_attempts
    ):
        logger.info(
            "Claim verification found unsupported claims (attempt %d); repairing.",
            repair_attempts + 1,
        )
        answer = answer_repairer.repair(query, answer, evidence, verifications)
        repair_attempts += 1
        claims = claim_extractor.extract(query, answer)
        verifications = claim_verifier.verify(claims, evidence)

    citation_mappings = []
    if citation_alignment_enabled:
        answer, citation_mappings = citation_aligner.align_per_claim(answer, evidence, verifications)

    grounding = build_grounding_info(
        verifications=verifications,
        evidence=evidence,
        task_type=answer_plan.task_type if answer_plan else None,
        repair_attempts=repair_attempts,
        generation_prompt_version=generation_prompt_version,
        claim_verifier_prompt_version=claim_verifier_prompt_version,
        citation_mappings=citation_mappings,
        answer=answer,
    )
    if manifest is not None:
        # What the answer established, folded back into what the question required.
        from app.services.evidence.manifest import reconcile

        manifest.bind_evidence_ids(evidence)
        reconcile(manifest, verifications, answer)
    # Citation validation + the verdict: what the user receives is decided HERE,
    # not left to a badge. May replace the draft with an explicit abstention.
    answer, grounding = apply_validation(answer, grounding, settings, manifest)
    return ClaimPipelineResult(answer=answer, grounding=grounding, repair_attempts=repair_attempts)
