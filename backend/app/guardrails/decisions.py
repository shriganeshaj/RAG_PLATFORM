"""The typed outcome of every guardrail check.

One vocabulary for every stage (input, context, generation, output, ingestion), so the
pipeline, the trace, the telemetry and the admin dashboard all speak about the same thing.

    ALLOW                 proceed unchanged
    ALLOW_WITH_REDACTION  proceed, but with parts of the content removed or neutralised
    REJECT                refuse the request / drop the item; do not continue
    ABSTAIN               the system cannot answer safely or faithfully; say so
    REQUIRE_APPROVAL      a human must approve before a high-impact action runs
    ERROR                 the guardrail itself failed

ERROR is a first-class decision on purpose: a guardrail that throws must never quietly turn
into ALLOW. Every ERROR carries `enforced_as`, the action the caller must take (REJECT for
anything that protects access or limits, which is the default), so "the check broke" is
visible in telemetry and is acted on, not ignored.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class Action(str, Enum):
    ALLOW = "ALLOW"
    ALLOW_WITH_REDACTION = "ALLOW_WITH_REDACTION"
    REJECT = "REJECT"
    ABSTAIN = "ABSTAIN"
    REQUIRE_APPROVAL = "REQUIRE_APPROVAL"
    ERROR = "ERROR"


class Stage(str, Enum):
    INPUT = "input"
    AUTHORIZATION = "authorization"
    CONTEXT = "context"
    GENERATION = "generation"
    OUTPUT = "output"
    TOOL = "tool"
    INGESTION = "ingestion"
    CONFIG = "config"


class Reason(str, Enum):
    """Stable, machine-readable reason codes. Dashboards group by these, so a code is never
    renamed; a new situation gets a new code."""
    OK = "ok"
    # input
    QUERY_TOO_LONG = "query_too_long"
    QUERY_TOO_MANY_TOKENS = "query_too_many_tokens"
    QUERY_EMPTY_AFTER_NORMALISATION = "query_empty_after_normalisation"
    QUERY_CONTROL_CHARACTERS = "query_control_characters"
    INJECTION_SUSPECTED = "injection_suspected"
    INJECTION_REJECTED = "injection_rejected"
    INJECTION_DISCUSSION = "injection_discussion"
    # context
    CHUNK_UNAUTHORIZED = "chunk_unauthorized"
    CHUNK_WRONG_COLLECTION = "chunk_wrong_collection"
    CHUNK_DOCUMENT_GONE = "chunk_document_gone"
    CHUNK_INJECTION_QUARANTINED = "chunk_injection_quarantined"
    CHUNK_INJECTION_FLAGGED = "chunk_injection_flagged"
    CHUNK_DUPLICATE = "chunk_duplicate"
    CHUNK_LIMIT = "chunk_limit"
    CONTEXT_EMPTY = "context_empty"
    CONTEXT_STALE = "context_stale"
    CONTEXT_CONTRADICTORY = "context_contradictory"
    # generation / grounding
    UNSUPPORTED_CLAIMS = "unsupported_claims"
    INVALID_CITATIONS = "invalid_citations"
    UNVERIFIED_STREAM = "unverified_stream"
    # output
    SECRET_REDACTED = "secret_redacted"
    PII_REDACTED = "pii_redacted"
    PROMPT_LEAK = "prompt_leak"
    UNSAFE_MARKUP = "unsafe_markup"
    EXTERNAL_IMAGE_REMOVED = "external_image_removed"
    OUTPUT_TOO_LONG = "output_too_long"
    # tools
    TOOL_NOT_ALLOWED = "tool_not_allowed"
    TOOL_ARGS_INVALID = "tool_args_invalid"
    TOOL_NOT_AUTHORIZED = "tool_not_authorized"
    TOOL_BUDGET_EXCEEDED = "tool_budget_exceeded"
    TOOL_NEEDS_APPROVAL = "tool_needs_approval"
    # ingestion
    FILE_CONTENT_MISMATCH = "file_content_mismatch"
    FILE_ENCRYPTED = "file_encrypted"
    FILE_ACTIVE_CONTENT = "file_active_content"
    # the guardrail itself
    GUARD_TIMEOUT = "guard_timeout"
    GUARD_FAILURE = "guard_failure"
    POLICY_INVALID = "policy_invalid"
    CLASSIFIER_UNAVAILABLE = "classifier_unavailable"


@dataclass
class GuardrailDecision:
    action: Action
    stage: Stage
    reason: Reason = Reason.OK
    policy_version: str = ""
    # Short, content-free facts (counts, scores, pattern names). Never the user's text, never
    # a document's text, never a secret: this goes into traces, telemetry and the audit log.
    details: dict[str, Any] = field(default_factory=dict)
    latency_ms: float = 0.0
    # For ERROR only: what the caller must do about it. REJECT unless policy says a failing
    # *advisory* check may be treated as a flag.
    enforced_as: Optional[Action] = None

    @property
    def effective(self) -> Action:
        """What the pipeline must act on: the action itself, or `enforced_as` for an ERROR."""
        if self.action is Action.ERROR:
            return self.enforced_as or Action.REJECT
        return self.action

    @property
    def allowed(self) -> bool:
        return self.effective in (Action.ALLOW, Action.ALLOW_WITH_REDACTION)

    @property
    def blocks(self) -> bool:
        return not self.allowed

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action.value, "effective": self.effective.value, "stage": self.stage.value,
            "reason": self.reason.value, "policy_version": self.policy_version,
            "details": self.details, "latency_ms": round(self.latency_ms, 2),
        }


def allow(stage: Stage, *, policy_version: str = "", reason: Reason = Reason.OK, **details: Any) -> GuardrailDecision:
    return GuardrailDecision(Action.ALLOW, stage, reason, policy_version, dict(details))


def reject(stage: Stage, reason: Reason, *, policy_version: str = "", **details: Any) -> GuardrailDecision:
    return GuardrailDecision(Action.REJECT, stage, reason, policy_version, dict(details))


def abstain(stage: Stage, reason: Reason, *, policy_version: str = "", **details: Any) -> GuardrailDecision:
    return GuardrailDecision(Action.ABSTAIN, stage, reason, policy_version, dict(details))


def redacted(stage: Stage, reason: Reason, *, policy_version: str = "", **details: Any) -> GuardrailDecision:
    return GuardrailDecision(Action.ALLOW_WITH_REDACTION, stage, reason, policy_version, dict(details))


def error(
    stage: Stage, reason: Reason, *, policy_version: str = "", enforced_as: Action = Action.REJECT, **details: Any,
) -> GuardrailDecision:
    return GuardrailDecision(Action.ERROR, stage, reason, policy_version, dict(details), enforced_as=enforced_as)


# Severity order, used to combine several decisions into the one that governs.
_SEVERITY = {
    Action.ALLOW: 0, Action.ALLOW_WITH_REDACTION: 1, Action.ABSTAIN: 2,
    Action.REQUIRE_APPROVAL: 3, Action.REJECT: 4, Action.ERROR: 4,
}


def strictest(decisions: list[GuardrailDecision]) -> GuardrailDecision:
    """The most restrictive of several decisions (an ERROR counts at its enforced severity)."""
    if not decisions:
        raise ValueError("strictest() of no decisions")
    return max(decisions, key=lambda d: _SEVERITY[d.effective])
