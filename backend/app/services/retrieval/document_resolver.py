"""Which documents does a question name, and which are versions of each other?

Chunk-level retrieval is blind to documents. Ask "What is the refund window?" of
a knowledge base holding Refund Policy v1.0 and v2.0 and the reranker, scoring
each chunk against the question, may keep one version and drop the other because
the second "doesn't answer the question" -- when the disagreement between them
IS the answer. Ask "How many seats does the Business plan include in the 2024
pricing sheet?" and nothing in a chunk of that sheet says 2024; only the
filename does.

This module answers two cheap, deterministic questions from document metadata
alone (filename + the opening text of each document, i.e. its title/code/version
line; no model call):

  mentions   which documents does the question refer to by name, version, year
             or code ("the 2024 pricing sheet", "Version 1.0", "POL-RF-2024-03")?
             Scored by IDF-weighted token overlap, so a word every filename
             shares ("kestrel") counts for nothing and "2024" counts for a lot.

  families   which documents are versions of one document ("refund_policy_v1",
             "refund_policy_v2")? Filenames are reduced to a family key by
             removing version-looking tokens (v2, 2024, 1.0, draft, final...).

If the question's version tokens pick out exactly one member of a family, that
member is PINNED and its siblings are left alone (asking about the 2023 sheet must
not drag the 2024 numbers into the context). If they don't, every member is
wanted -- that is the conflicting-evidence case.
"""
from __future__ import annotations

import math
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from app.core.logger import get_logger
from app.services.retrieval.query_terms import STOPWORDS

logger = get_logger(__name__)

_TOKEN = re.compile(r"[a-z0-9]+(?:[.\-][a-z0-9]+)*")
_VERSION = re.compile(r"^(?:v\d+(?:\.\d+)*|\d{4}|\d+(?:\.\d+)+|rev\d*|draft|final|copy|old|new|latest|current)$")
_EXTENSION = re.compile(r"\.(?:pdf|docx?|txt|md|csv|xlsx?|pptx?|html?)$", re.IGNORECASE)

#: Words so common in questions about documents that matching them says nothing.
#: ("policy", "sheet", "report" and "guide" are NOT here: they still help tell
#: one kind of document from another.)
_GENERIC = frozenset({
    "document", "documents", "doc", "docs", "file", "files", "page", "pages",
    "version", "versions", "policies", "section", "table", "figure",
})


def _tokens(text: str) -> set[str]:
    out: set[str] = set()
    for tok in _TOKEN.findall((text or "").lower()):
        out.add(tok)
        # A compound ("pol-rf-2024-03", "ebook_ai") also matches by its parts.
        if "-" in tok or "." in tok:
            out.update(p for p in re.split(r"[.\-]", tok) if p)
    return out


def _version_tokens(tokens: set[str]) -> set[str]:
    return {t for t in tokens if _VERSION.match(t)}


def family_key(filename: str) -> str:
    """Filename with its version-looking tokens removed ("refund_policy_v2.docx"
    -> "refund_policy"). Two documents sharing a key are versions of one thing."""
    stem = _EXTENSION.sub("", filename or "").lower()
    parts = [p for p in re.split(r"[\s_\-]+", stem) if p and not _VERSION.match(p)]
    return "_".join(parts)


_IDENTIFIER = re.compile(r"^(?=.*\d)[A-Za-z0-9]+(?:[_\-./][A-Za-z0-9]+)+$")


def label_tokens(filename: str, head: str) -> frozenset:
    """What a document is CALLED: its filename, its title line, and any code it
    carries (POL-RF-2024-03). Not its first paragraph of prose.

    The opening 400 characters used to be tokenised whole, so "business days" in a
    refund question matched a vendor-payment policy whose first lines happened to
    say so, and that unrelated document was "named" by the question. A document is
    mentioned by its name, not by what it happens to say."""
    title = next((ln.strip() for ln in (head or "").splitlines() if ln.strip()), "")[:160]
    codes = " ".join(
        w.strip(".,;:()[]") for w in (head or "").split() if _IDENTIFIER.match(w.strip(".,;:()[]"))
    )
    return frozenset(_tokens(_EXTENSION.sub("", filename or "")) | _tokens(title) | _tokens(codes))


@dataclass
class DocLabel:
    id: str
    filename: str
    tokens: frozenset[str]
    family: str


@dataclass
class Resolution:
    """What a question says about documents.

    `named`      documents the question refers to (best first)
    `pinned`     the subset the question's version/year tokens select uniquely
                 within a family -- retrieval should favour these and NOT add siblings
    `siblings`   {document_id: [other versions of it]} for documents in `named`
                 that the question does not disambiguate
    """

    named: list[str] = field(default_factory=list)
    pinned: list[str] = field(default_factory=list)
    siblings: dict[str, list[str]] = field(default_factory=dict)
    scores: dict[str, float] = field(default_factory=dict)

    def telemetry(self) -> dict:
        return {
            "named": self.named, "pinned": self.pinned,
            "families_with_conflict_risk": len({k for k in self.siblings}),
        }


class DocumentResolver:
    def __init__(self, metadata_store, settings=None, ttl_seconds: float = 60.0):
        self.metadata_store = metadata_store
        self.settings = settings
        self._ttl = ttl_seconds
        self._cache: dict[tuple, tuple[float, list[DocLabel]]] = {}
        self._lock = threading.Lock()

    # -- Labels --------------------------------------------------------------

    def labels(self, collection_id: str, allowed_document_ids=None) -> list[DocLabel]:
        if not hasattr(self.metadata_store, "document_labels"):
            return []
        key = (collection_id, None if allowed_document_ids is None else frozenset(allowed_document_ids))
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(key)
            if hit and now - hit[0] < self._ttl:
                return hit[1]
        try:
            rows = self.metadata_store.document_labels(
                collection_id, None if allowed_document_ids is None else sorted(allowed_document_ids),
            )
        except Exception:  # noqa: BLE001 -- resolution is an optimisation, never a failure mode
            logger.debug("Document label lookup failed.", exc_info=True)
            return []
        labels = [
            DocLabel(
                id=r["id"], filename=r["filename"],
                tokens=label_tokens(r["filename"], r.get("head", "")),
                family=family_key(r["filename"]),
            )
            for r in rows
        ]
        with self._lock:
            self._cache[key] = (now, labels)
        return labels

    # -- Resolution ----------------------------------------------------------

    def resolve(
        self, query: str, collection_id: str, allowed_document_ids=None, max_named: int = 4,
        min_documents: int = 3,
    ) -> Resolution:
        labels = self.labels(collection_id, allowed_document_ids)
        if len(labels) < min_documents:
            return Resolution()

        n = len(labels)
        df: dict[str, int] = {}
        for lab in labels:
            for t in lab.tokens:
                df[t] = df.get(t, 0) + 1

        def idf(t: str) -> float:
            return math.log((n + 1) / (df.get(t, 0) + 1)) + 0.0

        q_tokens = {
            t for t in _tokens(query)
            if t not in STOPWORDS and t not in _GENERIC and len(t) > 1
        }
        if not q_tokens:
            return Resolution()

        scores: dict[str, float] = {}
        for lab in labels:
            matched = q_tokens & lab.tokens
            # A token present in (nearly) every document identifies none of them.
            weight = sum(idf(t) for t in matched if df.get(t, 0) < max(3, 0.5 * n))
            if weight > 0:
                scores[lab.id] = weight
        if not scores:
            return Resolution()

        best = max(scores.values())
        # Floor scales with the collection: the most any single token can score is
        # ln(n+1), so a fixed number would demand a unique word in a small corpus
        # and accept a common one in a large corpus. 0.4*ln(n+1) means "one fairly
        # rare token, or several moderately rare ones".
        floor = max(0.4 * math.log(n + 1), 0.6 * best)
        by_id = {lab.id: lab for lab in labels}
        named = [d for d, s in sorted(scores.items(), key=lambda kv: -kv[1]) if s >= floor][:max_named]

        # Version/year tokens in the question select among family members.
        q_versions = _version_tokens(q_tokens)
        families: dict[str, list[str]] = {}
        for lab in labels:
            if lab.family:
                families.setdefault(lab.family, []).append(lab.id)

        pinned: list[str] = []
        siblings: dict[str, list[str]] = {}
        keep: list[str] = []
        for doc_id in named:
            lab = by_id[doc_id]
            members = families.get(lab.family, [doc_id])
            if len(members) < 2:
                keep.append(doc_id)
                continue
            selected = [m for m in members if q_versions and (q_versions & by_id[m].tokens)] if q_versions else []
            if selected and len(selected) < len(members):
                # The question picked a version: keep only those, pin them.
                if doc_id in selected:
                    keep.append(doc_id)
                    pinned.append(doc_id)
                continue
            keep.append(doc_id)
            others = [m for m in members if m != doc_id]
            if others and len(others) <= 3:
                siblings[doc_id] = others
        return Resolution(
            named=keep, pinned=pinned, siblings=siblings,
            scores={d: round(scores[d], 3) for d in keep},
        )

    def siblings_of(
        self, document_ids: list[str], collection_id: str, allowed_document_ids=None,
        query: str = "", max_per_family: int = 3,
    ) -> dict[str, list[str]]:
        """Other versions of the given documents, unless the question picks one.

        Used on documents retrieval already surfaced: even when the question
        never names the document, finding Refund Policy v1.0 should bring v2.0
        along, because the answer may differ between them.
        """
        labels = self.labels(collection_id, allowed_document_ids)
        if not labels:
            return {}
        by_id = {lab.id: lab for lab in labels}
        families: dict[str, list[str]] = {}
        for lab in labels:
            if lab.family:
                families.setdefault(lab.family, []).append(lab.id)
        q_versions = _version_tokens(_tokens(query)) if query else set()
        out: dict[str, list[str]] = {}
        for doc_id in document_ids:
            lab = by_id.get(doc_id)
            if lab is None:
                continue
            members = families.get(lab.family, [])
            if len(members) < 2 or len(members) - 1 > max_per_family:
                continue
            if q_versions and any(q_versions & by_id[m].tokens for m in members):
                continue  # the question chose a version; do not widen it
            out[doc_id] = [m for m in members if m != doc_id]
        return out


_resolver: Optional[DocumentResolver] = None
