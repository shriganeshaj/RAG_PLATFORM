"""
Claim verification: judges each extracted claim against the actual evidence
set and classifies HOW it is supported (direct / entailed / derived /
contradicted / unsupported / ambiguous). Gated by CLAIM_VERIFICATION_ENABLED.

Trust boundary, enforced in code (not just prompted for), matching Rule 9/10
of the upgrade spec ("no fake citations", "no unsupported external facts"):
  - `supported` is recomputed from support_type + confidence threshold rather
    than trusted verbatim from the judge's own `supported` field — a
    "contradicted" or "unsupported" verdict can never count as supported no
    matter what the raw JSON said.
  - `evidence_ids` are filtered to ids that actually exist in the evidence
    set passed in. The verifier can never cite evidence that wasn't given to
    it — there is no way for it to invent an evidence_id that survives.
  - A "derived" (calculated) claim gets a deterministic corroboration check
    (calc_utils.corroborates) as a confidence adjustment, not a hard
    override — see calc_utils.py's docstring for why full claim parsing
    isn't attempted, and CLAIM_VERIFICATION_THRESHOLD for where the
    downgrade actually bites.

A judge-call failure never crashes the pipeline (same convention as every
other LLM-judged service here) — it marks every claim of that batch
AMBIGUOUS/unsupported so a repair pass or the MCP gate downstream sees an
honest "could not verify", never a fabricated pass.
"""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional, Protocol

from app.core.config import get_settings
from app.core.llm_client import chat_completion
from app.core.logger import get_logger
from app.core.llm_ledger import submit_in_context
from app.core.prompts import CLAIM_VERIFICATION_SYSTEM_PROMPT, CLAIM_VERIFICATION_TEMPLATE
from app.models.schemas import CalculationResult, Claim, ClaimVerification, EvidenceItem, SupportType
from app.services.claims import calc_utils

logger = get_logger(__name__)

VerifyFn = Callable[[list[Claim], list[EvidenceItem]], list[ClaimVerification]]

_VALID_SUPPORT_TYPES = {t.value for t in SupportType}
_POSITIVE_SUPPORT_TYPES = {SupportType.DIRECT, SupportType.ENTAILED, SupportType.DERIVED}


class ClaimVerifierProtocol(Protocol):
    def verify(self, claims: list[Claim], evidence: list[EvidenceItem]) -> list[ClaimVerification]: ...


class ClaimVerifier:
    def __init__(self, verify_fn: Optional[VerifyFn] = None, settings=None):
        self._verify_fn = verify_fn or self._llm_verify
        self.settings = settings or get_settings()

    def verify(self, claims: list[Claim], evidence: list[EvidenceItem]) -> list[ClaimVerification]:
        if not claims:
            return []
        if not evidence:
            return [
                ClaimVerification(
                    claim_id=c.claim_id, claim_text=c.text, supported=False,
                    support_type=SupportType.UNSUPPORTED, evidence_ids=[], confidence=1.0,
                    note="No evidence was retrieved for this query.",
                )
                for c in claims
            ]

        try:
            raw_verifications = self._verify_batched(claims, evidence)
        except Exception:
            logger.exception("Claim verification failed; marking claims ambiguous rather than passing them.")
            raw_verifications = []

        return self._reconcile(claims, raw_verifications, evidence)

    def _verify_batched(self, claims: list[Claim], evidence: list[EvidenceItem]) -> list[ClaimVerification]:
        """Judge the claims, in parallel batches when there are many.

        One call judging every claim has output proportional to the number of
        claims, and output length is what dominates LLM latency: a 15-claim answer
        measured a p95 of ~72 s end to end on this deployment. Claims are verified
        independently against the same evidence, so splitting them is exact -- same
        prompt, same rules, fewer claims per call -- and the calls overlap.

        A batch that fails costs only ITS claims: they get no verdict, which
        `_reconcile` records as AMBIGUOUS (unsupported). Before, one failed call
        marked every claim unverifiable.
        """
        size = int(getattr(self.settings, "claim_verify_batch_size", 0) or 0)
        if size <= 0 or len(claims) <= size:
            return self._verify_fn(claims, evidence)

        batches = [claims[i:i + size] for i in range(0, len(claims), size)]
        workers = min(len(batches), int(getattr(self.settings, "claim_verify_max_parallel", 4) or 4))
        results: list[ClaimVerification] = []
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="claim-verify") as pool:
            futures = [submit_in_context(pool, self._verify_fn, batch, evidence) for batch in batches]
            for batch, future in zip(batches, futures):
                try:
                    results.extend(future.result())
                except Exception:  # noqa: BLE001 -- one bad batch must not cost the rest
                    logger.exception(
                        "A claim-verification batch of %d failed; those claims will be marked ambiguous.", len(batch),
                    )
        return results

    def _reconcile(
        self, claims: list[Claim], raw_verifications: list[ClaimVerification],
        evidence: list[EvidenceItem],
    ) -> list[ClaimVerification]:
        by_claim_id = {v.claim_id: v for v in raw_verifications}
        evidence_by_id = {e.evidence_id: e for e in evidence}
        threshold = getattr(self.settings, "claim_verification_threshold", 0.5)

        results: list[ClaimVerification] = []
        for claim in claims:
            raw = by_claim_id.get(claim.claim_id)
            if raw is None:
                results.append(ClaimVerification(
                    claim_id=claim.claim_id, claim_text=claim.text, supported=False,
                    support_type=SupportType.AMBIGUOUS, evidence_ids=[], confidence=0.0,
                    note="Verifier returned no result for this claim.",
                ))
                continue

            valid_evidence_ids = [eid for eid in raw.evidence_ids if eid in evidence_by_id]
            support_type = raw.support_type
            confidence = raw.confidence
            note = raw.note
            calculation: Optional[CalculationResult] = None

            if support_type == SupportType.DERIVED and valid_evidence_ids:
                support_type, confidence, note, calculation = self._verify_derived_claim(
                    claim, valid_evidence_ids, evidence_by_id, support_type, confidence, note,
                )

            supported = (
                support_type in _POSITIVE_SUPPORT_TYPES
                and confidence >= threshold
                and bool(valid_evidence_ids)
            )
            results.append(ClaimVerification(
                claim_id=claim.claim_id,
                claim_text=claim.text,
                supported=supported,
                support_type=support_type,
                evidence_ids=valid_evidence_ids,
                confidence=confidence,
                note=note,
                calculation=calculation,
            ))
        return results

    @staticmethod
    def _verify_derived_claim(
        claim: Claim, evidence_ids: list[str], evidence_by_id: dict[str, EvidenceItem],
        support_type: SupportType, confidence: float, note: str,
    ) -> tuple[SupportType, float, str, Optional[CalculationResult]]:
        """Phase 2 §9: never trust the LLM's stated arithmetic blindly. When
        calc_utils can deterministically compute the claim's operation from
        the cited evidence, THAT result is authoritative:
          - agreement confirms the claim (support_type stays DERIVED,
            confidence raised to a confirmed level — unlike the old
            corroboration-only check, an independently VERIFIED calculation
            is real positive evidence, not just a failure to disprove).
          - disagreement forces support_type to CONTRADICTED regardless of
            what the judge said, so the repair loop (when enabled) rewrites
            the wrong number instead of the answer silently keeping it.
        When deterministic computation can't resolve the claim (missing/
        ambiguous operand, unit mismatch, an operation calc_utils.
        detect_operation couldn't classify), falls back to the original
        soft corroboration check — a downgrade-only signal, never a hard
        override, since it isn't proof either way. calc_utils.compute_from_
        evidence()'s own docstring covers exactly which refusals apply."""
        claim_numbers = calc_utils.extract_numbers(claim.text)
        operation = calc_utils.detect_operation(claim.text)

        if operation is not None and claim_numbers:
            evidence_texts = [(eid, evidence_by_id[eid].to_evaluation_text()) for eid in evidence_ids]
            calc_result = calc_utils.compute_from_evidence(operation, evidence_texts)
            if calc_result.result is not None:
                claimed_value = claim_numbers[-1]
                unit_suffix = f" {calc_result.unit}" if calc_result.unit else ""
                if calc_utils.approx_equal(calc_result.result, claimed_value):
                    return (
                        SupportType.DERIVED, max(confidence, 0.95),
                        f"Confirmed by deterministic calculation: {calc_result.result}{unit_suffix}.",
                        calc_result,
                    )
                return (
                    SupportType.CONTRADICTED, 0.0,
                    (
                        f"Deterministic calculation gives {calc_result.result}{unit_suffix}, "
                        f"not {claimed_value} as the claim states."
                    ),
                    calc_result,
                )
            logger.debug(
                "Deterministic calculation could not resolve claim %r: %s",
                claim.text, calc_result.error,
            )

        # Fallback: soft corroboration only (downgrade, never a hard
        # override) — see calc_utils.corroborates()'s docstring.
        if not claim_numbers:
            return support_type, confidence, note, None
        evidence_numbers: list[float] = []
        for eid in evidence_ids:
            evidence_numbers.extend(calc_utils.extract_numbers(evidence_by_id[eid].to_evaluation_text()))
        if calc_utils.corroborates(evidence_numbers, claim_numbers[-1]):
            return support_type, confidence, note, None
        logger.debug(
            "Derived claim %r not corroborated by deterministic check; halving confidence.", claim.text,
        )
        return support_type, confidence * 0.5, note, None

    def _llm_verify(self, claims: list[Claim], evidence: list[EvidenceItem]) -> list[ClaimVerification]:
        evidence_blocks = "\n\n".join(
            f"[{e.evidence_id}] ({e.source_type}) {e.to_evaluation_text()}" for e in evidence
        )
        numbered_claims = "\n".join(f"{c.claim_id}: {c.text}" for c in claims)
        prompt = CLAIM_VERIFICATION_TEMPLATE.format(
            evidence_blocks=evidence_blocks, numbered_claims=numbered_claims,
        )
        raw = chat_completion(
            messages=[
                {"role": "system", "content": CLAIM_VERIFICATION_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=getattr(self.settings, "verification_temperature", 0.0),
            max_tokens=1400,
        )
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            raise ValueError("Claim verification response contained no JSON object.")
        data = json.loads(match.group(0))
        raw_list = data.get("verifications")
        if not isinstance(raw_list, list):
            raise ValueError("Claim verification JSON missing a 'verifications' array.")

        out: list[ClaimVerification] = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            claim_id = str(item.get("claim_id") or "")
            if not claim_id:
                continue
            support_type_raw = item.get("support_type")
            support_type = (
                SupportType(support_type_raw) if support_type_raw in _VALID_SUPPORT_TYPES
                else SupportType.AMBIGUOUS
            )
            evidence_ids = item.get("evidence_ids")
            if not isinstance(evidence_ids, list):
                evidence_ids = []
            try:
                confidence = max(0.0, min(1.0, float(item.get("confidence", 0.0))))
            except (TypeError, ValueError):
                confidence = 0.0
            out.append(ClaimVerification(
                claim_id=claim_id,
                supported=bool(item.get("supported", False)),
                support_type=support_type,
                evidence_ids=[str(e) for e in evidence_ids],
                confidence=confidence,
                note=str(item.get("note") or ""),
            ))
        return out


_claim_verifier: Optional[ClaimVerifier] = None


def get_claim_verifier() -> ClaimVerifier:
    global _claim_verifier
    if _claim_verifier is None:
        _claim_verifier = ClaimVerifier()
    return _claim_verifier
