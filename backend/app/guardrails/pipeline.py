"""Glue between the guardrail service and the two orchestrators (linear and LangGraph).

Both backends finish an answer in different places; this is the one function they both call, so
the same checks, the same trace span and the same event happen whichever backend answered.
"""
from __future__ import annotations

import time
from dataclasses import replace
from typing import Optional

from app.guardrails.decisions import Reason
from app.guardrails.service import get_guardrails


def apply_output_guard(
    observability, trace_id: str, query: str, answer: str, chunks, access,
    latency: Optional[dict] = None, check_pii: bool = True,
) -> str:
    """Check a finished answer and return the text that may be shown.

    `chunks` are the passages that survived the context guardrail, i.e. the ones this caller is
    authorised to read: personal data that appears in them is the answer doing its job, personal
    data that appears nowhere the user was shown is redacted. Never raises; if the check itself
    fails the answer is withheld, not passed through."""
    guardrails = get_guardrails()
    tenant = getattr(access, "tenant_id", None)
    t0 = time.time()
    policy = guardrails.policy_for(tenant)
    if not check_pii:
        # A stored summary was written from documents this caller may read, but its own passages are
        # not at hand to prove it, so personal-data grounding cannot be judged. Everything else applies.
        policy = replace(policy, redact_pii=False)
    result = guardrails.check_output(
        answer, tenant_id=tenant, user_texts=[query], policy=policy,
        authorized_texts=[getattr(c, "text", "") for c in chunks or []],
    )
    decision = result.decision
    if latency is not None:
        latency["guardrail_output_ms"] = round((time.time() - t0) * 1000, 2)
    try:
        observability.start_span(trace_id, "guardrail_output")
        observability.end_span(trace_id, "guardrail_output", data={
            "action": decision.action.value, "reason": decision.reason.value, "stage": decision.stage.value,
            "policy_version": decision.policy_version, "latency_ms": round(decision.latency_ms, 2),
            "findings": len(result.findings),
        })
    except Exception:  # noqa: BLE001 — observability must not break the answer
        pass
    if decision.reason is not Reason.OK:
        guardrails.record(decision, tenant_id=tenant or "", trace_id=trace_id)
    return result.text


def guard_followups(followups, query: str, answer: str, access) -> list:
    """Suggested follow-up questions are model output that the UI renders as clickable text, so they get
    the same secret, markup and personal-data checks as the answer (the answer itself is the evidence a
    value in them must be grounded in). Never raises."""
    if not followups:
        return followups
    try:
        guardrails = get_guardrails()
        tenant = getattr(access, "tenant_id", None)
        return [
            guardrails.check_output(f, tenant_id=tenant, user_texts=[query], authorized_texts=[answer]).text
            for f in followups if isinstance(f, str)
        ]
    except Exception:  # noqa: BLE001
        return []
