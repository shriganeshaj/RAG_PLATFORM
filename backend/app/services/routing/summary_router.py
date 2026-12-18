"""Route "summarize the book / Adi Parva" questions to finished summaries.

Similarity retrieval is the wrong tool for these: it returns a few chunks that
resemble the wording of the question, never the whole book or the whole parva.
When the hierarchical summarizer has already produced and persisted the summary
(see SummarizationService._persist), the question is answered from it directly —
no retrieval, no generation, no rerank — in milliseconds.

The router is deliberately conservative. It answers only when it is SURE it holds
the right summary, and otherwise returns None so the normal retrieval path runs:

  * the question must read as a summarization request;
  * the scope must be unambiguous (an explicit document, or a collection with one
    ready document);
  * if the question names a specific division ("summarize Karna Parva") and no
    stored summary matches that name, it does NOT fall back to the whole-book
    summary — that would answer a different question.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from app.core.logger import get_logger
from app.core.prompts import SUMMARIZE_PROMPT_VERSION
from app.models.schemas import DocumentStatus
from app.services.retrieval.query_classifier import _SUMMARIZATION
from app.services.summarization.summary_cache import get_summary_cache

logger = get_logger(__name__)

# "<Name> parva", "chapter 5" ... a phrase that points at ONE division.
_DIVISION = re.compile(
    r"\b([A-Za-z][\w'\-]*)\s+(parva|book|chapter|section|canto|part)\b|"
    r"\b(parva|book|chapter|section|canto|part)\s+([IVXLCDM]+|\d+)\b",
    re.IGNORECASE,
)
_FILLER = {"the", "this", "that", "whole", "entire", "a", "an", "of", "in", "first", "last", "next"}


@dataclass(frozen=True)
class SummaryHit:
    doc_id: str
    level: str          # "book" | "part"
    name: str
    text: str
    page_start: int
    page_end: int

    @property
    def route(self) -> str:
        return f"summary:{self.level}"

    def answer(self) -> str:
        if self.level == "part":
            pages = f" (pages {self.page_start}–{self.page_end})" if self.page_end else ""
            return f"**Summary of {self.name}**{pages}\n\n{self.text}"
        return self.text


def is_summary_query(text: str) -> bool:
    return bool(_SUMMARIZATION.search(text or ""))


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", s.lower())}


def _names_a_division(query: str) -> bool:
    for m in _DIVISION.finditer(query):
        lead = (m.group(1) or "").lower()
        if lead and lead in _FILLER:
            continue  # "the book", "this section" -> not a specific division
        return True
    return False


def find_summary(
    query: str, collection_id: str, document_id: Optional[str], store, settings, access=None,
) -> Optional[SummaryHit]:
    """`access` is the caller's AccessScope for `collection_id` (already authorized
    by the endpoint). Stored summaries are keyed by document id alone, so THIS
    function is what keeps one caller from reading another's: the document must
    belong to the authorized collection, and, when the caller's access is
    restricted to specific documents, be one of them."""
    if not getattr(settings, "summary_routing_enabled", True) or not is_summary_query(query):
        return None

    allowed = getattr(access, "allowed_document_ids", None)

    def visible(doc_id: str) -> bool:
        return allowed is None or doc_id in allowed

    doc_id = document_id
    if doc_id:
        document = store.get_document(doc_id)
        # A foreign or unknown document id must not even reveal that it exists:
        # decline, and the normal (authorized) retrieval path runs instead.
        if document is None or document.collection_id != collection_id or not visible(doc_id):
            return None
    else:
        ready = [
            d for d in store.list_documents(collection_id)
            if getattr(d, "status", None) == DocumentStatus.READY and visible(d.id)
        ]
        if len(ready) != 1:
            return None  # ambiguous scope: a collection-wide summary has no single owner
        doc_id = ready[0].id

    try:
        rows = get_summary_cache(settings.summary_cache_path).list_document_summaries(doc_id)
    except Exception:  # noqa: BLE001
        logger.warning("Summary lookup failed; falling back to retrieval.", exc_info=True)
        return None
    # A summary written under a different prompt is a different artifact.
    rows = [r for r in rows if r["prompt_version"] == SUMMARIZE_PROMPT_VERSION]
    if not rows:
        return None

    q_words = _words(query)
    best, best_len = None, 0
    for r in rows:
        if r["level"] != "part":
            continue
        name_words = _words(r["name"])
        if name_words and name_words <= q_words and len(name_words) > best_len:
            best, best_len = r, len(name_words)
    if best is not None:
        return SummaryHit(doc_id, "part", best["name"], best["summary"], best["page_start"], best["page_end"])

    if _names_a_division(query):
        return None  # asked about a specific division we have no summary for

    book = next((r for r in rows if r["level"] == "book"), None)
    if book is None:
        return None
    return SummaryHit(doc_id, "book", "", book["summary"], book["page_start"], book["page_end"])
