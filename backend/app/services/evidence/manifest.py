"""The evidence manifest: what the question REQUIRES, and what the evidence has.

Claim verification asks one question: is each claim in the draft supported by the
evidence we gave the model? It cannot ask the question that comes first: did we
give the model the evidence the QUESTION needed? An answer assembled from one of
two conflicting policy versions has every claim supported and is still wrong; an
answer to "compare A and B" that covers A perfectly and never mentions B passes
claim verification with a clean record.

The manifest is that missing first question, answered before generation and
reconciled after it:

    required facts   one per piece of the question (a comparison subject, a clause,
                     an operand, or the whole question when it has no parts)
    status           SUPPORTED    relevant evidence exists for it
                     PARTIAL      evidence exists but is weak or incomplete
                     UNSUPPORTED  nothing retrieved addresses it
                     CONFLICTING  the evidence disagrees with itself about it

It is deterministic and costs no model call: scores come from the reranker (or,
without one, from term coverage), conflicts from comparing the values that
different VERSIONS of one document state for the same thing.

Three uses:
  * before generation, if nothing at all is supported, the request ends in an
    explicit insufficient-evidence response and no answer is generated;
  * before generation, the manifest becomes a short instruction to the generator:
    say there is nothing on B, report BOTH values of a disputed figure;
  * after claim verification, `reconcile` folds verified/contradicted claims back
    in, so the final status reflects what the ANSWER established.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Optional, Sequence

from app.services.retrieval.document_resolver import family_key
from app.services.retrieval.query_terms import STOPWORDS, content_tokens, fts_tokens


#: `ChatResponse.no_answer_reason` when nothing the question needs has evidence.
INSUFFICIENT_REASON = "insufficient_evidence"


class FactStatus(str, Enum):
    SUPPORTED = "supported"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"
    CONFLICTING = "conflicting"


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def _stem(token: str) -> str:
    """Minimal plural/verb folding so "guarantees" matches "guarantee"."""
    for suffix, replacement in (("ies", "y"), ("ses", "s"), ("ing", ""), ("es", ""), ("s", "")):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            return token[: len(token) - len(suffix)] + replacement
    return token


def _term_set(text: str) -> set[str]:
    return {_stem(t) for t in fts_tokens(text)}


_STRONG_ID = re.compile(r"^(?=.*[A-Za-z])(?=.*\d)[A-Za-z0-9]+(?:[_\-./][A-Za-z0-9]+)+$|^[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+$")


def strong_identifiers(query: str) -> list[str]:
    """Identifier-shaped words that must appear verbatim in evidence to count as
    found: codes with a digit and a joiner ("POL-RF-2024-03") or snake_case
    ("ERR_KQ_4031"). Ordinary hyphenated words ("fine-tuning") are NOT included --
    a document saying "fine-tuned" does not make the question unsupported."""
    out = []
    for word in (query or "").split():
        word = word.strip(".,;:!?()[]{}<>'\"’")
        if _STRONG_ID.match(word) and not _is_measure_phrase(word):
            out.append(word)
    return out


def _is_measure_phrase(word: str) -> bool:
    """"1024-dimensional", "100-million-document", "3-node": a number joined to plain
    lowercase words is a compound modifier, not a code. Evidence that says "1024-dim" or "100
    million documents" supports it, so demanding the literal token made a correct, retrieved
    answer look unsupported and the pipeline abstained (benchmark ab-08, cs-10). Codes keep
    their shape: an uppercase or mixed segment ("POL-RF-2024-03", "ERR-KQ-4031", "E-1001")
    or a digit inside a word ("gpt-4o") is never a measure phrase."""
    if "_" in word:
        return False                 # snake_case is an identifier, whatever its words
    segments = re.split(r"[\-./]", word)
    return any(s.isdigit() for s in segments) and all(s.isdigit() or (s.isalpha() and s.islower() and len(s) >= 3) for s in segments if s)


def _contains_identifier(evidence_text: str, identifier: str) -> bool:
    """Tokenised substring test, so "ERR-KQ-4031" and "ERR_KQ_4031" are one thing."""
    hay = " " + " ".join(fts_tokens(evidence_text)) + " "
    needle = " " + " ".join(fts_tokens(identifier)) + " "
    return needle in hay


# Number + unit ("14 days", "2.5%", "10 business days", "0.40 USD", "50 million").
_QUANTITY = re.compile(
    r"(\d[\d,]*(?:\.\d+)?)\s*(%|(?:business|working|calendar)\s+[A-Za-z]+|[A-Za-z]+)", re.IGNORECASE,
)
_MONTHS = frozenset({"january", "february", "march", "april", "may", "june", "july", "august",
                     "september", "october", "november", "december"})
_DAY_QUALIFIERS = frozenset({"business", "working", "calendar"})


def _quantities(sentence: str) -> dict[tuple[str, str], str]:
    """{(value, unit)} for every number-with-a-unit in the sentence. Values are
    normalised ("0.40" == "0.4", "1,000" == "1000") and "business days" folds into
    "day", so two phrasings of the same quantity compare equal. A number followed
    by a month name is a date, not a quantity, and is skipped. The value is the
    normalised (value, unit) key; the mapped string is the original wording."""
    found: dict[tuple[str, str], str] = {}
    for number, unit in _QUANTITY.findall(sentence):
        try:
            value = format(float(number.replace(",", "")), "g")
        except ValueError:
            continue
        if unit == "%":
            found[(value, "%")] = f"{number}%"
            continue
        words = unit.lower().split()
        if words[0] in _MONTHS or words[0] in STOPWORDS:
            continue
        head = words[1] if words[0] in _DAY_QUALIFIERS and len(words) > 1 else words[0]
        found[(value, _stem(head))] = f"{number} {unit}"
    return found


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text or "") if s.strip()]


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

@dataclass
class ManifestEntry:
    fact_id: str
    text: str                       # what the question needs here
    kind: str = "question"          # question | entity | clause | operand | document | hop
    subquery: Optional[int] = None
    label: str = ""
    status: FactStatus = FactStatus.UNSUPPORTED
    chunk_ids: list[str] = field(default_factory=list)       # evidence that addresses it
    evidence_ids: list[str] = field(default_factory=list)    # same, as E-numbers once assembled
    conflicting_chunk_ids: list[str] = field(default_factory=list)
    conflicting_evidence_ids: list[str] = field(default_factory=list)
    conflict_values: dict[str, list[str]] = field(default_factory=dict)  # document name -> values
    best_score: Optional[float] = None
    term_coverage: float = 0.0
    reason: str = ""
    addressed: Optional[bool] = None   # did the final answer speak to it (set by reconcile)

    def as_dict(self) -> dict:
        return {
            "fact_id": self.fact_id, "text": self.text, "kind": self.kind, "status": self.status.value,
            "evidence_ids": list(self.evidence_ids), "chunk_ids": list(self.chunk_ids),
            "conflicting_evidence_ids": list(self.conflicting_evidence_ids),
            "conflict_values": self.conflict_values, "best_score": self.best_score,
            "term_coverage": round(self.term_coverage, 3), "reason": self.reason, "addressed": self.addressed,
        }


@dataclass
class EvidenceManifest:
    entries: list[ManifestEntry] = field(default_factory=list)
    # {family: [document names]} for every family of which MORE THAN ONE version is
    # in the context. Independent of whether any figure conflicts: even when the
    # versions agree on the numbers the reader should be told which says what.
    version_families: dict[str, list[str]] = field(default_factory=dict)

    # -- Aggregates ----------------------------------------------------------
    def _with(self, status: FactStatus) -> list[ManifestEntry]:
        return [e for e in self.entries if e.status == status]

    @property
    def unsupported(self) -> list[ManifestEntry]:
        return self._with(FactStatus.UNSUPPORTED)

    @property
    def conflicting(self) -> list[ManifestEntry]:
        return self._with(FactStatus.CONFLICTING)

    @property
    def partial(self) -> list[ManifestEntry]:
        return self._with(FactStatus.PARTIAL)

    @property
    def nothing_supported(self) -> bool:
        """No required fact has any evidence at all: generating would be inventing."""
        return bool(self.entries) and all(e.status == FactStatus.UNSUPPORTED for e in self.entries)

    @property
    def overall(self) -> str:
        """grounded | partially_grounded | conflicting_evidence | insufficient_evidence"""
        if not self.entries or self.nothing_supported:
            return "insufficient_evidence"
        if self.conflicting:
            return "conflicting_evidence"
        if self.unsupported or self.partial:
            return "partially_grounded"
        return "grounded"

    def counts(self) -> dict[str, int]:
        return {s.value: len(self._with(s)) for s in FactStatus}

    def as_dict(self) -> dict:
        return {
            "status": self.overall, "counts": self.counts(), "facts": [e.as_dict() for e in self.entries],
            "version_families": self.version_families,
        }

    def telemetry(self) -> dict:
        return {"status": self.overall, "counts": self.counts(),
                "facts": [{"id": e.fact_id, "status": e.status.value, "best_score": e.best_score,
                           "coverage": round(e.term_coverage, 2), "reason": e.reason} for e in self.entries]}

    # -- Evidence-id binding --------------------------------------------------
    def bind_evidence_ids(self, evidence: Iterable[Any]) -> None:
        """Translate chunk ids to the E-numbers the answer cites."""
        by_chunk = {getattr(e, "chunk_id", None): getattr(e, "evidence_id", None) for e in evidence}
        for entry in self.entries:
            entry.evidence_ids = [by_chunk[c] for c in entry.chunk_ids if by_chunk.get(c)]
            entry.conflicting_evidence_ids = [
                by_chunk[c] for c in entry.conflicting_chunk_ids if by_chunk.get(c)
            ]

    # -- Generation guidance ---------------------------------------------------
    def prompt_note(self) -> str:
        """Instructions for the generator derived from what retrieval found.
        Empty when there is nothing to add (every fact cleanly supported)."""
        lines: list[str] = []
        for e in self.unsupported:
            lines.append(
                f"- No evidence was retrieved for: {e.label or 'the thing this question asks about'}. Say plainly that the sources "
                "contain nothing about it. Do not answer for it from general knowledge, and do not "
                "present a figure for it."
            )
        for e in self.conflicting:
            detail = "; ".join(f"{doc}: {', '.join(vals)}" for doc, vals in e.conflict_values.items())
            lines.append(
                f"- The sources DISAGREE about {e.label or 'the answer to this question'} ({detail}). Report every value with the "
                "document it comes from and cite each. Do not pick one silently. If a document says it "
                "supersedes another, say which is current."
            )
        for e in self.partial:
            lines.append(
                f"- Evidence for {e.label or 'this question'} is incomplete. State only what the sources say and "
                "name what they do not."
            )
        if self.unsupported and any(e.status in (FactStatus.SUPPORTED, FactStatus.PARTIAL, FactStatus.CONFLICTING)
                                    for e in self.entries):
            # Partial support is the common real case ("compare A and B" where B is
            # not in the knowledge base). Without this the generator tends to treat
            # the missing half as grounds to refuse the whole question.
            lines.append(
                "- Part of this question IS supported. Answer that part fully, and say which part has no "
                "evidence. Reply \"I don't know\" only when NOTHING the question asks about is supported."
            )
        if self.version_families and not self.conflicting:
            for names in self.version_families.values():
                lines.append(
                    f"- The context holds more than one version of the same document ({', '.join(names)}). "
                    "If the question names a version or year, answer from that one only. Otherwise say what "
                    "EACH version states, naming the document, and say which is newer if the documents say so."
                )
        if not lines:
            return ""
        return "\n\nEVIDENCE COVERAGE (determined before you answer; follow it):\n" + "\n".join(lines)

    # -- The explicit "cannot answer" response ---------------------------------
    def insufficient_message(self) -> str:
        wanted = [e.label or e.text for e in self.entries]
        if len(wanted) <= 1:
            return (
                "I couldn't find evidence in the knowledge base to answer this. Try rephrasing the question, "
                "or check that the relevant document has been uploaded."
            )
        listed = "; ".join(wanted[:4])
        return (
            f"I couldn't find evidence in the knowledge base for any part of this question ({listed}). "
            "Try rephrasing it, or check that the relevant documents have been uploaded."
        )


# ---------------------------------------------------------------------------
# Building the manifest (before generation)
# ---------------------------------------------------------------------------

def _chunk_text(chunk: Any) -> str:
    text = getattr(chunk, "display_text", None)
    return text if isinstance(text, str) else getattr(chunk, "text", "") or ""


def build_manifest(
    query: str,
    chunks: Sequence[Any],
    subqueries: Sequence[Any] = (),
    *,
    calibrated: bool = False,
    supported_min: float = 0.5,
    partial_min: float = 0.2,
) -> EvidenceManifest:
    """Classify each required fact against the chunks that survived reranking.

    `chunks` are RetrievedChunk-like (chunk_id, document_id, document_name, score,
    subqueries, text). `calibrated` says whether `score` is a real reranker
    verdict in 0..1; without it only term coverage is trusted, and a fact is never
    called UNSUPPORTED on score alone.
    """
    facts: list[tuple[str, str, Optional[int], str, str]] = []  # id, text, subquery, kind, label
    if subqueries:
        for i, sq in enumerate(subqueries):
            kind = getattr(sq, "kind", "clause")
            if kind == "hop":
                # A second-hop search is a means, not a requirement of the question.
                continue
            facts.append((f"F{len(facts) + 1}", getattr(sq, "text", ""), i, kind, getattr(sq, "label", "")))
    if not facts:
        facts.append(("F1", query, None, "question", ""))

    all_text = " ".join(_chunk_text(c) for c in chunks)
    identifiers = strong_identifiers(query)
    manifest = EvidenceManifest()

    for fact_id, text, sub, kind, label in facts:
        candidates = [c for c in chunks if sub is None or sub in (getattr(c, "subqueries", None) or [])]
        scores = [float(getattr(c, "score", 0.0)) for c in candidates]
        best = max(scores) if scores else None
        candidate_text = " ".join(_chunk_text(c) for c in candidates)
        terms = {_stem(t) for t in content_tokens(text)} if kind != "question" else {_stem(t) for t in content_tokens(query)}
        present = _term_set(candidate_text)
        coverage = (len(terms & present) / len(terms)) if terms else 0.0

        entry = ManifestEntry(
            fact_id=fact_id, text=text, kind=kind, subquery=sub, label=label,
            chunk_ids=[c.chunk_id for c in candidates], best_score=None if best is None else round(best, 4),
            term_coverage=coverage,
        )

        missing_ids = [i for i in identifiers if not _contains_identifier(all_text, i)]
        # An entity sub-query is only satisfied by passages that actually NAME the
        # entity: retrieval returns its top-k whether or not anything relevant
        # exists, so "something was retrieved for B" proves nothing by itself.
        identity_terms = {_stem(t) for t in fts_tokens(label)} if label and kind == "entity" else set()
        identity_ok = (not identity_terms) or identity_terms <= present

        if not candidates:
            entry.status, entry.reason = FactStatus.UNSUPPORTED, "no evidence was retrieved for this part"
        elif missing_ids and sub is None:
            entry.status = FactStatus.UNSUPPORTED
            entry.reason = f"{missing_ids[0]} appears in none of the retrieved evidence"
        elif not identity_ok:
            entry.status = FactStatus.UNSUPPORTED
            entry.reason = f"no retrieved passage mentions {label}"
        elif calibrated and best is not None:
            # With a real relevance score the score decides; term coverage must not
            # be able to downgrade a well-scored fact (the generator would hedge on
            # an answer the evidence plainly supports).
            if best >= supported_min:
                entry.status = FactStatus.SUPPORTED
            elif best >= partial_min:
                entry.status = FactStatus.PARTIAL
                entry.reason = "relevant but weak or incomplete evidence"
            else:
                entry.status = FactStatus.UNSUPPORTED
                entry.reason = f"best relevance {best:.2f} is below {partial_min:.2f}"
        else:
            if coverage >= 0.6:
                entry.status = FactStatus.SUPPORTED
            elif coverage >= 0.3 or sub is None:
                entry.status = FactStatus.PARTIAL
                entry.reason = "term coverage is low (no relevance score available)"
            else:
                entry.status = FactStatus.UNSUPPORTED
                entry.reason = "retrieved passages share too little with this part"

        if entry.status in (FactStatus.SUPPORTED, FactStatus.PARTIAL):
            _flag_version_conflict(entry, candidates, text if kind != "question" else query)
        manifest.entries.append(entry)

    families: dict[str, dict[str, str]] = {}
    for c in chunks:
        name = getattr(c, "document_name", "") or ""
        if name:
            families.setdefault(family_key(name), {})[getattr(c, "document_id", name)] = name
    manifest.version_families = {
        fam: sorted(docs.values()) for fam, docs in families.items() if fam and len(docs) >= 2
    }
    return manifest


def _flag_version_conflict(entry: ManifestEntry, candidates: Sequence[Any], fact_text: str) -> None:
    """Mark the fact CONFLICTING when two VERSIONS of one document state different
    values, in the same unit, for what the fact is about.

    Versions are documents whose filenames reduce to the same family key once
    version-looking tokens (v2, 2024, 1.0, final) are removed. "14 days" in v1
    against "30 days" in v2 is the case this exists for; two unrelated documents
    that happen to quote different numbers are NOT flagged here (that is for claim
    verification to catch)."""
    terms = {_stem(t) for t in content_tokens(fact_text)}
    if len(terms) < 1:
        return
    by_family: dict[str, dict[str, dict[tuple[str, str], str]]] = {}
    chunk_by_doc: dict[str, list[str]] = {}
    for c in candidates:
        name = getattr(c, "document_name", "") or ""
        if not name:
            continue
        family = family_key(name)
        quantities: dict[tuple[str, str], str] = {}
        for sentence in _sentences(_chunk_text(c)):
            overlap = terms & _term_set(sentence)
            if len(overlap) >= max(1, min(3, len(terms) // 3)):
                quantities.update(_quantities(sentence))
        by_family.setdefault(family, {}).setdefault(name, {}).update(quantities)
        chunk_by_doc.setdefault(name, []).append(c.chunk_id)

    for family, docs in by_family.items():
        if len(docs) < 2:
            continue
        names = sorted(docs)
        shared_unit_disagreement = False
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                units_a: dict[str, set[str]] = {}
                units_b: dict[str, set[str]] = {}
                for value, unit in docs[a]:
                    units_a.setdefault(unit, set()).add(value)
                for value, unit in docs[b]:
                    units_b.setdefault(unit, set()).add(value)
                for unit in set(units_a) & set(units_b):
                    if units_a[unit] != units_b[unit]:
                        shared_unit_disagreement = True
        if shared_unit_disagreement:
            entry.status = FactStatus.CONFLICTING
            entry.reason = f"versions of {family} state different values"
            entry.conflict_values = {n: sorted(docs[n].values()) for n in names if docs[n]}
            entry.conflicting_chunk_ids = [cid for n in names for cid in chunk_by_doc.get(n, [])]
            return


# ---------------------------------------------------------------------------
# Reconciling with claim verification (after generation)
# ---------------------------------------------------------------------------

def reconcile(manifest: EvidenceManifest, verifications: Sequence[Any], answer: str) -> EvidenceManifest:
    """Fold the verified claims back into the manifest.

    A fact with a CONTRADICTED claim becomes CONFLICTING; a SUPPORTED fact whose
    claims were not all supported drops to PARTIAL. Also records whether the answer
    spoke to each fact at all (`addressed`): an answer can be perfectly grounded and
    still ignore half of the question.
    """
    answer_terms = _term_set(answer or "")
    for entry in manifest.entries:
        terms = {_stem(t) for t in content_tokens(entry.label or entry.text)}
        entry.addressed = bool(terms) and (len(terms & answer_terms) / len(terms)) >= 0.5

        mine = [
            v for v in verifications
            if set(getattr(v, "evidence_ids", None) or []) & set(entry.evidence_ids)
        ]
        if any(getattr(getattr(v, "support_type", None), "value", "") == "contradicted" for v in mine):
            entry.status = FactStatus.CONFLICTING
            entry.reason = entry.reason or "a claim about this contradicts the evidence"
        elif mine and entry.status == FactStatus.SUPPORTED and not all(getattr(v, "supported", False) for v in mine):
            entry.status = FactStatus.PARTIAL
            entry.reason = "some claims about this could not be verified"
    return manifest
