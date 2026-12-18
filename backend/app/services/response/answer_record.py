"""The structured answer record and the single server-side verification status.

An answer travels as five things that used to be spread across `grounding`, `manifest`,
`no_answer_reason`, `provisional` and `claim_verified`, leaving each client to decide what they add up
to (the UI showed "Allowed" -- the statistical quality gate -- where a reader expected "verified").
This module builds one record from data the pipeline ALREADY produced; it makes no model call:

    direct_answer        the first sentence of the final answer
    supporting_claims    each checked claim with the evidence ids it rests on and whether it held
    missing_evidence     parts of the question the retrieved evidence does not support
    conflicts            parts where the sources disagree
    final_answer         the text the reader sees
    verification         one explicit status (below) + the reason

Status is deliberately hard to earn. `verified` requires claim verification to have actually run and
every claim to hold; anything skipped, timed out, failed or malformed is `unverified` (see
tests/test_verification_fail_closed.py for the fail-closed behaviour underneath).

    verified | partial | conflicting | insufficient | withheld | summary | unverified
"""
from __future__ import annotations

import re
from typing import Any, Optional

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9*\-\[#])")
INSUFFICIENT_REASONS = frozenset({"low_retrieval_relevance", "insufficient_evidence"})


def verification_status(
    *, grounding: Any = None, manifest: Optional[dict] = None, no_answer_reason: Optional[str] = None,
    route: Optional[str] = None, claim_verified: Optional[bool] = None,
) -> dict:
    """{status, reason}. Never `verified` unless verification ran and passed."""
    manifest_status = (manifest or {}).get("status")
    if route:
        return {"status": "summary", "reason": "answered from a stored summary; claims were not re-verified"}
    if no_answer_reason == "unverified_claims":
        return {"status": "withheld", "reason": "the draft failed claim verification and was not shipped"}
    if no_answer_reason in INSUFFICIENT_REASONS:
        return {"status": "insufficient", "reason": no_answer_reason}
    if manifest_status == "conflicting_evidence":
        return {"status": "conflicting", "reason": "the retrieved sources disagree"}
    if manifest_status == "insufficient_evidence":
        return {"status": "insufficient", "reason": "no part of the question is supported by the evidence"}
    if grounding is not None:
        verified = bool(getattr(grounding, "verified", False))
        if verified and manifest_status != "partially_grounded":
            return {"status": "verified", "reason": "every claim was checked against the cited evidence"}
        reason = getattr(grounding, "failure_reason", None) or (
            "part of the question has no supporting evidence" if manifest_status == "partially_grounded"
            else "some claims are not supported"
        )
        return {"status": "partial", "reason": reason}
    if manifest_status == "partially_grounded":
        return {"status": "partial", "reason": "part of the question has no evidence; claims were not individually verified"}
    why = "claim verification did not run" if claim_verified is None else "the answer was streamed before its claims were verified"
    return {"status": "unverified", "reason": why}


def direct_answer(text: str, limit: int = 400) -> str:
    """The opening sentence (or first line), which the answer prompts require to BE the answer."""
    body = (text or "").strip()
    if not body:
        return ""
    # Skip heading lines: "## Summary" is a title, the answer is the first sentence under it.
    lines = [l.strip() for l in body.splitlines() if l.strip()]
    first_line = next((l for l in lines if not l.startswith("#")), lines[0].lstrip("#").strip())
    parts = _SENTENCE_END.split(first_line, maxsplit=1)
    return parts[0][:limit]


def build_answer_record(
    *, answer: str, grounding: Any = None, manifest: Optional[dict] = None,
    no_answer_reason: Optional[str] = None, route: Optional[str] = None,
    claim_verified: Optional[bool] = None, provisional: bool = False,
) -> dict:
    claims = []
    for c in getattr(grounding, "claims", None) or []:
        claims.append({
            "id": c.claim_id, "text": c.claim_text, "supported": bool(c.supported),
            "support_type": getattr(c.support_type, "value", str(c.support_type)),
            "evidence_ids": list(c.evidence_ids or []),
        })
    facts = (manifest or {}).get("facts") or []
    missing = [
        {"fact": f.get("text") or f.get("fact_id"), "status": f.get("status"), "reason": f.get("reason", "")}
        for f in facts if f.get("status") in ("unsupported", "partial")
    ]
    conflicts = [
        {"fact": f.get("text") or f.get("fact_id"), "evidence_ids": f.get("conflicting_evidence_ids", []),
         "values": f.get("conflict_values", {})}
        for f in facts if f.get("status") == "conflicting"
    ]
    status = verification_status(
        grounding=grounding, manifest=manifest, no_answer_reason=no_answer_reason, route=route,
        claim_verified=claim_verified,
    )
    return {
        "direct_answer": direct_answer(answer),
        "supporting_claims": claims,
        "missing_evidence": missing,
        "conflicts": conflicts,
        "final_answer": answer,
        "verification": {**status, "provisional": bool(provisional)},
    }
