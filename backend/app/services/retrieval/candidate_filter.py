"""Drop candidates that cannot help BEFORE the context is built.

The token allocator already drops duplicates, cover pages and unscored expansions -- but only when the
prompt is over budget. Below the budget they still ride along: tokens the model must read, and noise the
answer can latch onto. This runs unconditionally and is deliberately conservative: every rule is recall
safe by construction.

  duplicates   identical text (after whitespace / case folding), or a chunk wholly contained in a
               better-ranked kept chunk. The better-ranked one stays.
  front matter a cover / copyright / contents page, early in the document. NOT removed when the question is
               about exactly that ("who published ...", "what edition", "table of contents").
  low-value    an image whose only text is a stub (no caption, no OCR worth reading) and whose score is low.
  images       NOT removed when the question is about figures, images, diagrams, logos ...

A rule never empties the context: at least `keep_at_least` candidates survive, and the removed ones are
returned with the reason so the trace shows exactly what was dropped and why.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from app.models.schemas import NodeType, RetrievedChunk

_FRONT_MATTER = re.compile(
    r"(o'?reilly|isbn|all rights reserved|copyright|first edition|printed in|cover designer|"
    r"table of contents|colophon|about the author)", re.I,
)
#: A question that is ABOUT the front matter or about visual content must keep those candidates.
_ASKS_FRONT_MATTER = re.compile(
    r"\b(publish\w*|publisher|isbn|edition|copyright|licen[sc]e\w*|author\w*|written by|cover|"
    r"table of contents|contents page|colophon|acknowledg\w+|preface|foreword|dedicat\w+)\b", re.I,
)
_ASKS_VISUAL = re.compile(
    r"\b(figure|fig\.?|image|images|diagram|chart|graph|plot|logo|picture|photo|screenshot|illustration|"
    r"icon|visual|shown|depict\w*|draw\w*)\b", re.I,
)


@dataclass
class FilterReport:
    removed: list[dict]
    kept: int

    def telemetry(self) -> dict:
        by_reason: dict[str, int] = {}
        for r in self.removed:
            by_reason[r["reason"]] = by_reason.get(r["reason"], 0) + 1
        return {"kept": self.kept, "removed": len(self.removed), "by_reason": by_reason,
                "removed_ids": [r["chunk_id"] for r in self.removed]}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _is_front_matter(chunk: RetrievedChunk) -> bool:
    if chunk.page_number is not None and chunk.page_number > 6:
        return False
    text = chunk.text or ""
    return bool(_FRONT_MATTER.search(text)) and len(re.findall(r"[.!?]\s", text)) < 6


def _is_low_value_image(chunk: RetrievedChunk, min_score: float) -> bool:
    if chunk.node_type != NodeType.IMAGE:
        return False
    body = (chunk.text or "").strip()
    caption = (getattr(chunk, "caption", "") or "").strip()
    return len(body) < 80 and not caption and float(chunk.score or 0.0) < min_score


def filter_candidates(
    chunks: Sequence[RetrievedChunk], query: str, *, keep_at_least: int = 3, image_min_score: float = 0.3,
) -> tuple[list[RetrievedChunk], FilterReport]:
    """Returns (kept chunks in their original order, what was removed and why)."""
    chunks = list(chunks)
    asks_front = bool(_ASKS_FRONT_MATTER.search(query or ""))
    asks_visual = bool(_ASKS_VISUAL.search(query or ""))

    drop: dict[str, str] = {}
    kept_texts: list[tuple[str, str, str]] = []               # (document_id, chunk_id, text) of survivors
    for c in chunks:
        text = _norm(c.text)
        if text:
            # Same document only: identical text in two documents is two citable sources, not a repeat.
            if any(doc == c.document_id and (text == t or (len(text) <= len(t) and text in t))
                   for doc, _, t in kept_texts):
                drop[c.chunk_id] = "duplicate"
                continue
        if not asks_front and _is_front_matter(c):
            drop[c.chunk_id] = "front_matter"
            continue
        if not asks_visual and _is_low_value_image(c, image_min_score):
            drop[c.chunk_id] = "low_value_image"
            continue
        kept_texts.append((c.document_id, c.chunk_id, text))

    # Never strip the context below `keep_at_least`: put back the best-ranked removals (original order).
    survivors = len(chunks) - len(drop)
    if survivors < min(keep_at_least, len(chunks)):
        for c in chunks:
            if survivors >= min(keep_at_least, len(chunks)):
                break
            if drop.get(c.chunk_id) in ("front_matter", "low_value_image"):   # a duplicate adds nothing
                del drop[c.chunk_id]
                survivors += 1

    kept = [c for c in chunks if c.chunk_id not in drop]
    removed = [{"chunk_id": c.chunk_id, "reason": drop[c.chunk_id]} for c in chunks if c.chunk_id in drop]
    return kept, FilterReport(removed=removed, kept=len(kept))
