"""Final-response validation: the last step of the grounded pipeline.

    generated answer
      -> claim extraction
      -> evidence verification
      -> citation validation          <- here
      -> PASS / REPAIRED / PARTIAL / UNVERIFIED / ABSTAIN   <- and here: the verdict
                                                              decides what the user
                                                              actually receives

Until now the claim pipeline only *annotated* an answer (a "Partially grounded"
badge) and then returned it regardless. This module makes the verification result
the thing that decides the final response, with the same rules for the linear and
LangGraph backends (both call `apply_validation`).

Verdicts
    PASS        every checkable claim is supported (or there are none): ship as is.
    REPAIRED    claims were unsupported at first, the repair loop fixed them: ship
                the repaired answer.
    PARTIAL     most claims are supported but some are not. The sentences that make
                the unsupported claims are REMOVED (VALIDATION_REMOVE_UNSUPPORTED),
                and the answer says plainly what was left out. Never silent.
    UNVERIFIED  the answer makes factual statements but no claim could be extracted
                from it, so NOTHING was checked. It ships, labelled as unchecked --
                an answer that was never verified must not look like one that was.
    ABSTAIN     a claim contradicts the sources, or too few claims are supported:
                do NOT ship the draft; return an explicit "could not verify" answer.

Citation validation runs first and independently of the verdict. Every `[E#]`
marker must name a real piece of evidence in THIS response with a usable location
(document and page or section), and -- when CITATION_SUPPORT_CHECK_ENABLED -- must
point at a passage that actually fits its sentence: see claims/citations.py.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from app.models.schemas import GroundingInfo, SupportType
from app.services.claims.citations import CitationReport, validate_and_repair


class Verdict(str, Enum):
    PASS = "pass"
    REPAIRED = "repaired"
    PARTIAL = "partial"
    UNVERIFIED = "unverified"
    ABSTAIN = "abstain"


ABSTAIN_REASON = "unverified_claims"

UNVERIFIED_MESSAGE = (
    "I found related passages in the knowledge base, but I couldn't verify an answer against "
    "them well enough to give it safely. Try rephrasing the question or narrowing it to a "
    "specific document or section."
)

_CITATION = re.compile(r"\[(E\d+)\]")
_MAX_LISTED = 3

# A statement that the sources LACK something ("the evidence does not contain...")
# is the answer being honest, not a factual claim about the world. The verifier
# cannot *support* an absence, so counting these as unsupported would punish the
# model for doing exactly what we want, and "Not verified: the evidence does not
# contain X" reads as nonsense. They are left out of the verdict entirely.
_SOURCE_SUBJECT = (
    r"(?:evidence|sources?|context|documents?|text|passages?|excerpts?|material|records?|"
    r"information|data|knowledge base|provided|retrieved|available)"
)
_DISCLAIMER = re.compile(
    # "the evidence / provided text ... does not contain|mention|specify ..."
    rf"\b{_SOURCE_SUBJECT}\b[^.;]{{0,60}}?\b(?:does not|do not|doesn't|don't|did not|didn't|cannot|can't|"
    r"could not|couldn't|is not|are not|isn't|aren't|was not|were not)\s+(?:\w+\s+){0,3}?"
    r"(?:contain|include|mention|specify|provide|state|say|describe|cover|address|determin\w*|"
    r"answer|enough|sufficient|clear)\b"
    # "no information / insufficient evidence / not enough data ..."
    r"|\b(?:no|insufficient|not enough|lack\w*|missing)\s+(?:\w+\s+){0,3}?"
    r"(?:information|evidence|data|details?|mention|context|sources?|record)\b"
    # "X is not mentioned / provided / specified ..."
    r"|\bnot (?:mentioned|provided|specified|stated|found|addressed|available in)\b",
    re.IGNORECASE,
)

# "I don't know based on the available information." and its variants: an
# abstention, not a factual answer.
_NO_ANSWER = re.compile(
    r"^\s*(?:i\s+(?:don'?t|do not)\s+know|i\s+(?:couldn'?t|could not)\s+find)\b", re.IGNORECASE,
)


def is_disclaimer(claim_text: str) -> bool:
    return bool(claim_text and _DISCLAIMER.search(claim_text))


def _is_substantive(answer: str) -> bool:
    """Does the answer assert anything checkable? A greeting, a refusal or a pure
    disclaimer does not; an answer with numbers or several content words does."""
    text = answer or ""
    if _NO_ANSWER.match(text):
        return False
    if re.search(r"\d", text):
        return True
    return len(re.findall(r"[A-Za-z]{4,}", text)) >= 8 and not _DISCLAIMER.search(text)


@dataclass
class ValidationOutcome:
    verdict: Verdict
    answer: str
    reason: str = ""
    invalid_citations_removed: int = 0
    unverified_claims: list[str] = field(default_factory=list)
    removed_sentences: list[str] = field(default_factory=list)
    citations: Optional[CitationReport] = None


def validate_citations(answer: str, valid_ids: set[str]) -> tuple[str, int]:
    """Drop `[E#]` markers that do not name evidence in this response."""
    removed = 0

    def keep(match: re.Match) -> str:
        nonlocal removed
        if match.group(1) in valid_ids:
            return match.group(0)
        removed += 1
        return ""

    cleaned = _CITATION.sub(keep, answer or "")
    if removed:
        # Closing the gap a removed marker leaves ("fact . ", "fact  .").
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
        cleaned = re.sub(r"[ \t]+([.,;:!?])", r"\1", cleaned)
    return cleaned, removed


def drop_unsupported_sentences(answer: str, unsupported_claims: list[str], supported_claims: list[str]) -> tuple[str, list[str]]:
    """Remove from `answer` the sentences that make an unverified claim.

    A sentence is matched to the claim it overlaps most (the same token-overlap
    matching citation alignment uses). It is dropped only if that best match is an
    UNSUPPORTED claim: when a supported claim restates the very same sentence, the
    sentence stays. Returns (new answer, the sentences removed).
    """
    from app.services.claims.citation_aligner import (  # local: aligner imports schemas only
        _MATCH_THRESHOLD, _SEGMENT_SPLIT_RE, _content_tokens, _overlap_ratio,
    )

    if not unsupported_claims:
        return answer, []
    segments = [s for s in _SEGMENT_SPLIT_RE.split(answer or "") if s != ""]
    is_separator = [bool(_SEGMENT_SPLIT_RE.fullmatch(s)) for s in segments]
    bad = [(c, _content_tokens(c)) for c in unsupported_claims]
    good = [(c, _content_tokens(c)) for c in supported_claims]

    kept: list[str] = []
    removed: list[str] = []
    drop_next_separator = False
    for segment, sep in zip(segments, is_separator):
        if sep:
            if not drop_next_separator:
                kept.append(segment)
            drop_next_separator = False
            continue
        tokens = _content_tokens(segment)
        worst = max((_overlap_ratio(t, tokens) for _, t in bad), default=0.0)
        best_good = max((_overlap_ratio(t, tokens) for _, t in good), default=0.0)
        if worst >= _MATCH_THRESHOLD and worst > best_good:
            removed.append(segment.strip())
            drop_next_separator = True
            continue
        kept.append(segment)
    cleaned = "".join(kept).strip()
    return cleaned, removed


def decide(
    answer: str, grounding: GroundingInfo, settings=None,
) -> ValidationOutcome:
    """Turn a verification result into a verdict and the response to ship."""
    min_rate = float(getattr(settings, "validation_min_support_rate", 0.7))
    abstain_on_contradiction = bool(getattr(settings, "validation_abstain_on_contradiction", True))
    check_support = bool(getattr(settings, "citation_support_check_enabled", False))
    remove_unsupported = bool(getattr(settings, "validation_remove_unsupported", False))

    cleaned, citations = validate_and_repair(answer, grounding.evidence, repair=check_support)
    removed = citations.removed

    # Only genuine factual claims are judged; honest "the sources don't say"
    # disclaimers are not (see _DISCLAIMER).
    checkable = [c for c in grounding.claims if not is_disclaimer(c.claim_text)]
    supported = sum(1 for c in checkable if c.supported)
    contradicted = sum(1 for c in checkable if c.support_type == SupportType.CONTRADICTED)
    unverified = [c.claim_text for c in checkable if not c.supported and c.claim_text]

    if not checkable:
        if not grounding.claims and _is_substantive(cleaned):
            # Nothing was extracted from an answer that asserts things. The old rule
            # read "no claims" as "no problems"; it means "nothing was checked".
            note = "\n\n> **Not verified:** no individual claims could be extracted from this answer, so it was not checked against the sources."
            return ValidationOutcome(
                Verdict.UNVERIFIED, cleaned + note, "answer was not checked: no claims could be extracted",
                removed, citations=citations,
            )
        return ValidationOutcome(Verdict.PASS, cleaned, "no checkable claims", removed, citations=citations)

    if contradicted and abstain_on_contradiction:
        return ValidationOutcome(
            Verdict.ABSTAIN, UNVERIFIED_MESSAGE,
            f"{contradicted} claim(s) contradict the evidence", removed, unverified, citations=citations,
        )

    rate = supported / len(checkable)
    if rate < min_rate:
        return ValidationOutcome(
            Verdict.ABSTAIN, UNVERIFIED_MESSAGE,
            f"only {supported}/{len(checkable)} claims supported (minimum {min_rate:.0%})",
            removed, unverified, citations=citations,
        )

    if supported == len(checkable):
        verdict = Verdict.REPAIRED if grounding.repair_attempts else Verdict.PASS
        reason = "repaired until every claim was supported" if grounding.repair_attempts else "all claims supported"
        return ValidationOutcome(verdict, cleaned, reason, removed, citations=citations)

    removed_sentences: list[str] = []
    body = cleaned
    if remove_unsupported:
        trimmed, removed_sentences = drop_unsupported_sentences(
            cleaned, unverified, [c.claim_text for c in checkable if c.supported],
        )
        if removed_sentences and not trimmed.strip():
            return ValidationOutcome(
                Verdict.ABSTAIN, UNVERIFIED_MESSAGE, "every statement in the draft was unverified",
                removed, unverified, removed_sentences, citations,
            )
        if removed_sentences:
            body = trimmed

    listed = unverified[:_MAX_LISTED]
    more = len(unverified) - len(listed)
    if removed_sentences:
        lead = "**Left out because it could not be verified against the sources:** "
    else:
        lead = "**Not verified against the sources:** "
    note = "\n\n> " + lead + "; ".join(listed) + (f"; and {more} more" if more > 0 else "") + "."
    return ValidationOutcome(
        Verdict.PARTIAL, body + note,
        f"{supported}/{len(checkable)} claims supported"
        + (f"; {len(removed_sentences)} unverified sentence(s) removed" if removed_sentences else ""),
        removed, unverified, removed_sentences, citations,
    )


def grounding_status(grounding: GroundingInfo, manifest=None, answer: str = "") -> str:
    """The single word the UI and the API report for how well-grounded an answer is.

    Strictest applicable wins: an abstention or an unchecked answer is never
    "grounded"; sources that disagree, or a part of the question with no evidence,
    cap it below "grounded" even when every claim in the answer was supported."""
    verdict = grounding.verdict
    if not grounding.claims and verdict == Verdict.PASS.value and _NO_ANSWER.match(answer or ""):
        # "I don't know" makes no claims, so nothing failed verification -- but an
        # answer that says nothing was found is not a grounded answer.
        return "insufficient_evidence"
    if verdict == Verdict.ABSTAIN.value:
        return "insufficient_evidence" if grounding.failure_reason in ("no_relevant_evidence", "insufficient_evidence") else "unverified"
    if verdict == Verdict.UNVERIFIED.value:
        return "unverified"
    overall = manifest.overall if manifest is not None else None
    if overall == "insufficient_evidence":
        return "insufficient_evidence"
    if overall == "conflicting_evidence":
        return "conflicting_evidence"
    if verdict == Verdict.PARTIAL.value or overall == "partially_grounded" or not grounding.verified:
        return "partially_grounded"
    return "grounded"


def apply_validation(
    answer: str, grounding: Optional[GroundingInfo], settings=None, manifest=None,
) -> tuple[str, Optional[GroundingInfo]]:
    """Run `decide`, record the verdict on the grounding info, and return the
    answer that should actually be shipped. A no-op when validation is disabled
    or there is nothing to validate against."""
    if grounding is None or not getattr(settings, "validation_enabled", True):
        return answer, grounding
    outcome = decide(answer, grounding, settings)
    grounding.verdict = outcome.verdict.value
    grounding.verdict_reason = outcome.reason
    grounding.invalid_citations_removed = outcome.invalid_citations_removed
    grounding.unverified_claims = outcome.unverified_claims
    grounding.removed_unsupported = outcome.removed_sentences
    if outcome.citations is not None:
        grounding.citation_checks = [c.as_dict() for c in outcome.citations.checks][:60]
        grounding.citations_reassigned = outcome.citations.reassigned
    if outcome.verdict is Verdict.ABSTAIN:
        grounding.failure_reason = grounding.failure_reason or "claim_verification_failed"
    if outcome.verdict in (Verdict.UNVERIFIED, Verdict.PARTIAL, Verdict.ABSTAIN):
        grounding.verified = False
    if manifest is not None:
        grounding.manifest = manifest.as_dict()
    grounding.grounding_status = grounding_status(grounding, manifest, outcome.answer)
    return outcome.answer, grounding


def abstained(grounding: Optional[GroundingInfo]) -> bool:
    return bool(grounding and grounding.verdict == Verdict.ABSTAIN.value)
