"""
Answer repair: rewrites a draft answer using ClaimVerifier's findings when
verification finds unsupported/contradicted claims. Gated by
ANSWER_REPAIR_ENABLED (only meaningful when CLAIM_VERIFICATION_ENABLED is
also on — see the LangGraph repair loop in services/workflow/nodes.py, which
is what actually decides WHEN to call this).

The repair prompt is given the SAME evidence the draft was, plus a per-claim
verification report — it never sees anything ClaimVerifier didn't already
check, so a repair pass cannot introduce a new, unverified claim class
without it being caught by the re-verification that follows (see
Settings.max_repair_attempts and the gate's max-retry guard against an
infinite loop).

Failure returns the ORIGINAL draft unchanged (never an empty string, never
raises) — a failed repair leaves the answer exactly as bad/good as it was
before the attempt, letting the outer loop's max_repair_attempts and the
existing MCP faithfulness gate be the final backstop.
"""
from __future__ import annotations

from typing import Callable, Optional, Protocol

from app.core.config import get_settings
from app.core.llm_client import chat_completion
from app.core.logger import get_logger
from app.core.prompts import ANSWER_REPAIR_SYSTEM_PROMPT, ANSWER_REPAIR_TEMPLATE
from app.models.schemas import ClaimVerification, EvidenceItem

logger = get_logger(__name__)

RepairFn = Callable[[str, str, list[EvidenceItem], list[ClaimVerification]], str]


class AnswerRepairerProtocol(Protocol):
    def repair(
        self, query: str, answer: str, evidence: list[EvidenceItem],
        verifications: list[ClaimVerification],
    ) -> str: ...


class AnswerRepairer:
    def __init__(self, repair_fn: Optional[RepairFn] = None, settings=None):
        self._repair_fn = repair_fn or self._llm_repair
        self.settings = settings or get_settings()

    def repair(
        self, query: str, answer: str, evidence: list[EvidenceItem],
        verifications: list[ClaimVerification],
    ) -> str:
        try:
            repaired = self._repair_fn(query, answer, evidence, verifications)
        except Exception:
            logger.exception("Answer repair failed; keeping the pre-repair draft.")
            return answer
        repaired = (repaired or "").strip()
        return repaired or answer

    def _llm_repair(
        self, query: str, answer: str, evidence: list[EvidenceItem],
        verifications: list[ClaimVerification],
    ) -> str:
        evidence_blocks = "\n\n".join(
            f"[{e.evidence_id}] ({e.source_type}) {e.to_generation_text()}" for e in evidence
        )
        verification_report = "\n".join(
            f"{v.claim_id} [{'OK' if v.supported else v.support_type.value.upper()}]: "
            f"{v.claim_text!r} — evidence: {v.evidence_ids or 'none'}"
            + (f"; {v.note}" if v.note else "")
            for v in verifications
        )
        prompt = ANSWER_REPAIR_TEMPLATE.format(
            query=query, evidence_blocks=evidence_blocks, answer=answer,
            verification_report=verification_report,
        )
        return chat_completion(
            messages=[
                {"role": "system", "content": ANSWER_REPAIR_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=getattr(self.settings, "verification_temperature", 0.0),
            max_tokens=1600,
        )


_answer_repairer: Optional[AnswerRepairer] = None


def get_answer_repairer() -> AnswerRepairer:
    global _answer_repairer
    if _answer_repairer is None:
        _answer_repairer = AnswerRepairer()
    return _answer_repairer
