"""Citation validation: does each citation point at something real, and does the
passage it points at actually say what the sentence says?

Three separate failures, each handled differently:

  dangling      "[E7]" or "[4]" when only E1-E3 / three sources exist. The marker
                names nothing. Always removed.

  mislocated    the marker resolves, but to a source with no usable location (no
                document, no page). A citation a reader cannot follow is not a
                citation. Reported, not rewritten -- the source is real; its
                metadata is what is broken.

  unsupported   the marker resolves to a real source that does not contain what the
                sentence claims. The classic case is a model citing [1] for a
                figure that appears only in [3]. If another source in the set DOES
                support the sentence, the marker is pointed at it; if none does,
                the marker is removed rather than left asserting something false.
                ("Do not preserve incorrect citations just because the LLM wrote
                them.")

"Supports" is deliberately a cheap, conservative lexical test, not a model call:
the share of the sentence's content words found in the cited text. The threshold is
low enough that honest paraphrase passes; what it catches is a citation with
nothing in common with its sentence.

Numbers play a narrower role. A number in the sentence that is absent from the cited
passage is NOT evidence the citation is wrong -- "$599 - $199 = $400" quotes a
derived figure no source contains -- so numbers never remove a citation. They only
re-point one: if the sentence's numbers appear verbatim in a different source that
also fits the sentence, that source is the better citation.

A sentence with fewer than four content words carries too little signal to judge
and is left alone.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from app.services.retrieval.query_terms import content_tokens

_MARKER = re.compile(r"\[(E\d+|\d+)\]")
_SEGMENT_SPLIT = re.compile(r"(\n|(?<=[.!?])\s+(?=[A-Z0-9\[]))")
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_DANGLING_PUNCT = re.compile(r"[ \t]+([.,;:!?])")
_DOUBLE_SPACE = re.compile(r"[ \t]{2,}")

#: A cited passage must share at least this fraction of the sentence's content
#: words, or (when the sentence has numbers) at least one of its numbers.
MIN_WORD_SUPPORT = 0.2
#: Another source must clear this bar before a marker is re-pointed at it.
REASSIGN_WORD_SUPPORT = 0.5


@dataclass
class CitationCheck:
    marker: str                       # "E3" or "3"
    resolved: bool
    action: str = "kept"              # kept | removed_unknown | removed_unsupported | reassigned
    evidence_id: Optional[str] = None
    document_id: str = ""
    document_name: str = ""
    page_number: int = 0
    page_end: int = 0
    section_path: str = ""
    location_valid: bool = False
    supported: Optional[bool] = None
    reassigned_to: Optional[str] = None

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}


@dataclass
class CitationReport:
    checks: list[CitationCheck] = field(default_factory=list)

    @property
    def removed(self) -> int:
        return sum(1 for c in self.checks if c.action.startswith("removed"))

    @property
    def reassigned(self) -> int:
        return sum(1 for c in self.checks if c.action == "reassigned")

    @property
    def invalid_locations(self) -> int:
        return sum(1 for c in self.checks if c.resolved and not c.location_valid)

    def telemetry(self) -> dict:
        return {
            "markers": len(self.checks), "removed": self.removed, "reassigned": self.reassigned,
            "invalid_locations": self.invalid_locations,
        }


def _numbers(text: str) -> set[str]:
    out = set()
    for raw in _NUMBER.findall(text or ""):
        try:
            out.add(format(float(raw.replace(",", "")), "g"))
        except ValueError:
            continue
    return out


MIN_SENTENCE_WORDS = 4


def support_score(sentence: str, source_text: str) -> tuple[float, bool]:
    """(share of the sentence's content words present in the source,
    whether every number in the sentence appears in the source).

    A sentence too short to judge scores 1.0: no signal is not evidence of error."""
    bare = _MARKER.sub("", sentence)
    sentence_words = set(content_tokens(bare))
    numbers = _numbers(bare)
    numbers_ok = (not numbers) or numbers <= _numbers(source_text)
    if len(sentence_words) < MIN_SENTENCE_WORDS:
        return 1.0, numbers_ok
    source_words = set(content_tokens(source_text))
    return len(sentence_words & source_words) / len(sentence_words), numbers_ok


def _location(evidence: Any) -> tuple[str, str, int, int, str]:
    return (
        getattr(evidence, "document_id", "") or "",
        getattr(evidence, "document_name", "") or "",
        int(getattr(evidence, "page_number", 0) or 0),
        int(getattr(evidence, "page_end", 0) or 0),
        getattr(evidence, "section_path", "") or "",
    )


def _evidence_text(evidence: Any) -> str:
    for attr in ("to_evaluation_text", "to_generation_text"):
        fn = getattr(evidence, attr, None)
        if callable(fn):
            return fn()
    return getattr(evidence, "content", None) or getattr(evidence, "text", "") or ""


def validate_and_repair(
    answer: str,
    evidence: Sequence[Any],
    *,
    positional: bool = False,
    repair: bool = True,
) -> tuple[str, CitationReport]:
    """Check every `[E#]` (or, with `positional`, `[n]`) marker in `answer`.

    `evidence` items need `evidence_id`, `document_id` and page fields (an
    EvidenceItem) -- or, with `positional=True`, are simply the returned sources
    in order, addressed as 1-based positions. Returns the answer with dangling and
    unsupported markers removed (and re-pointed where another source supports the
    sentence) plus a report of every marker examined.
    """
    report = CitationReport()
    if not answer:
        return answer, report

    by_label: dict[str, Any] = {}
    for i, ev in enumerate(evidence, start=1):
        by_label[str(i) if positional else getattr(ev, "evidence_id", f"E{i}")] = ev

    segments = [s for s in _SEGMENT_SPLIT.split(answer) if s != ""]
    out: list[str] = []
    for segment in segments:
        if _SEGMENT_SPLIT.fullmatch(segment) or not _MARKER.search(segment):
            out.append(segment)
            continue

        rewritten = segment
        for label in dict.fromkeys(_MARKER.findall(segment)):
            is_evidence_style = label.startswith("E")
            if positional == is_evidence_style:
                continue  # a marker of the other style is not ours to judge here
            ev = by_label.get(label)
            check = CitationCheck(marker=label, resolved=ev is not None)
            if ev is None:
                check.action = "removed_unknown"
                rewritten = rewritten.replace(f"[{label}]", "")
                report.checks.append(check)
                continue

            doc_id, doc_name, page, page_end, section = _location(ev)
            check.evidence_id = getattr(ev, "evidence_id", None) if not positional else None
            check.document_id, check.document_name = doc_id, doc_name
            check.page_number, check.page_end, check.section_path = page, page_end, section
            check.location_valid = bool(doc_id) and (page > 0 or bool(section))

            share, numbers_ok = support_score(segment, _evidence_text(ev))
            words_ok = share >= MIN_WORD_SUPPORT
            check.supported = words_ok
            if repair and not words_ok:
                better = _better_source(segment, by_label, label)
                if better is not None:
                    check.action, check.reassigned_to = "reassigned", better
                    rewritten = rewritten.replace(f"[{label}]", f"[{better}]")
                else:
                    check.action = "removed_unsupported"
                    rewritten = rewritten.replace(f"[{label}]", "")
            elif repair and not numbers_ok:
                # The words fit but the figures do not: possibly a derived value
                # (leave it) -- or the figure lives in another source (re-point).
                better = _better_source(segment, by_label, label, require_numbers=True)
                if better is not None:
                    check.action, check.reassigned_to = "reassigned", better
                    rewritten = rewritten.replace(f"[{label}]", f"[{better}]")
            report.checks.append(check)
        out.append(_tidy(rewritten) if rewritten != segment else rewritten)
    return "".join(out), report


def _better_source(
    sentence: str, by_label: dict[str, Any], current: str, require_numbers: bool = False,
) -> Optional[str]:
    """Another source that fits the sentence clearly better than `current`.
    `require_numbers` insists the sentence actually HAS numbers and the source
    contains them all (used when the current source matched on words only)."""
    has_numbers = bool(_numbers(_MARKER.sub("", sentence)))
    if require_numbers and not has_numbers:
        return None
    best_label, best_share = None, 0.0
    for label, ev in by_label.items():
        if label == current:
            continue
        share, numbers_ok = support_score(sentence, _evidence_text(ev))
        if not numbers_ok:
            continue
        floor = MIN_WORD_SUPPORT if require_numbers else REASSIGN_WORD_SUPPORT
        if share >= floor and share > best_share:
            best_label, best_share = label, share
    return best_label


def _tidy(text: str) -> str:
    text = _DANGLING_PUNCT.sub(r"\1", text)
    return _DOUBLE_SPACE.sub(" ", text)
