"""
Deduplication and diversity selection over a ranked candidate list.

The problem this solves is concrete: hybrid retrieval over a chunked document
routinely returns chunks 101, 102, 103 and 104 — four overlapping windows of
the same paragraph. They look like four sources and are one, so they crowd out
genuinely different evidence, inflate the prompt, and make an answer look
better-corroborated than it is.

Three filters, cheapest first:

  1. Exact id repeats      — belt and braces against a fusion/expansion bug.
  2. Near-duplicate text   — token-set Jaccard over the display text. Chosen
                             over embedding similarity deliberately: it needs
                             no model call, is deterministic (so a regression
                             test can assert on it), and overlapping windows of
                             one paragraph share most of their tokens, which is
                             exactly the case that has to be caught.
  3. Source concentration  — optional caps on chunks per document and per
                             section.

Recall safety: the caps are applied as a PREFERENCE, not a hard truncation.
Anything skipped by a cap is held back and used to backfill if the pass ends
short of the requested count, so enabling diversity can never return fewer
results than the caller asked for when candidates exist. Near-duplicates are
never backfilled — the whole point is that they add nothing.

Nodes pulled in by expansion (graph, entity, neighbour) are passed through
untouched: they are attached context, they were never ranked, and diversity
rules aimed at ranked hits would drop the caption that made retrieving a figure
worthwhile.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

from app.core.config import get_settings
from app.core.logger import get_logger
from app.models.schemas import RetrievedChunk

logger = get_logger(__name__)

#: retrieved_via values that mean "attached context, not a ranked hit".
ATTACHED_VIA = ("graph", "entity", "neighbor")

_TOKEN = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> frozenset[str]:
    return frozenset(_TOKEN.findall((text or "").lower()))


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    intersection = len(a & b)
    if not intersection:
        return 0.0
    return intersection / len(a | b)


def numeric_tokens(tokens: frozenset[str]) -> frozenset[str]:
    """Tokens that are figures: "30", "2024", "45ms". A word that merely contains a
    digit ("word12", "p99") is an identifier, not a quantity, and is excluded."""
    return frozenset(t for t in tokens if t[:1].isdigit())


def is_near_duplicate(a: frozenset[str], b: frozenset[str], threshold: float) -> bool:
    """Token-set Jaccard at or above `threshold` AND the same figures.

    Overlapping windows of one paragraph, or a document uploaded twice, share
    their numbers. Two VERSIONS of a policy can share 95% of their words and
    differ in the one number that matters ("14 days" / "30 days"); calling those
    duplicates would delete exactly the evidence that the sources disagree. So a
    pair whose numeric tokens differ is never a duplicate, however similar the
    prose.
    """
    return jaccard(a, b) >= threshold and numeric_tokens(a) == numeric_tokens(b)


@dataclass
class DiversityStats:
    """What the pass actually removed — reported on the retrieval span so a
    thinner context set is explainable rather than mysterious."""

    input_count: int = 0
    output_count: int = 0
    duplicate_ids: int = 0
    near_duplicates: int = 0
    document_capped: int = 0
    section_capped: int = 0
    backfilled: int = 0
    dropped_examples: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "input_count": self.input_count,
            "output_count": self.output_count,
            "duplicate_ids": self.duplicate_ids,
            "near_duplicates": self.near_duplicates,
            "document_capped": self.document_capped,
            "section_capped": self.section_capped,
            "backfilled": self.backfilled,
        }


class DiversitySelector:
    def __init__(self, settings=None):
        self.settings = settings or get_settings()

    def select(
        self, chunks: list[RetrievedChunk], limit: Optional[int] = None,
    ) -> tuple[list[RetrievedChunk], DiversityStats]:
        """Filter a ranked list to `limit` diverse, non-redundant hits.

        Input order is assumed to be best-first and is preserved; this stage
        only ever removes, never reorders. Reordering here would silently
        undo the reranker's judgement.
        """
        stats = DiversityStats(input_count=len(chunks))
        if not chunks:
            return [], stats

        attached = [c for c in chunks if c.retrieved_via in ATTACHED_VIA]
        ranked = [c for c in chunks if c.retrieved_via not in ATTACHED_VIA]

        enabled = getattr(self.settings, "dedup_enabled", True)
        threshold = float(getattr(self.settings, "near_duplicate_threshold", 0.92))
        max_per_document = int(getattr(self.settings, "max_chunks_per_document", 0) or 0)
        max_per_section = int(getattr(self.settings, "max_chunks_per_section", 0) or 0)

        kept: list[RetrievedChunk] = []
        deferred: list[RetrievedChunk] = []
        seen_ids: set[str] = set()
        kept_tokens: list[frozenset[str]] = []
        per_document: dict[str, int] = {}
        per_section: dict[tuple[str, str], int] = {}

        for chunk in ranked:
            if chunk.chunk_id in seen_ids:
                stats.duplicate_ids += 1
                continue
            seen_ids.add(chunk.chunk_id)

            if enabled and threshold < 1.0:
                tokens = tokenize(chunk.display_text)
                if any(is_near_duplicate(tokens, other, threshold) for other in kept_tokens):
                    stats.near_duplicates += 1
                    if len(stats.dropped_examples) < 5:
                        stats.dropped_examples.append(chunk.chunk_id)
                    continue
            else:
                tokens = frozenset()

            document_count = per_document.get(chunk.document_id, 0)
            section_key = (chunk.document_id, chunk.section_path or "")
            section_count = per_section.get(section_key, 0)

            if max_per_document and document_count >= max_per_document:
                stats.document_capped += 1
                deferred.append(chunk)
                continue
            if max_per_section and section_count >= max_per_section:
                stats.section_capped += 1
                deferred.append(chunk)
                continue

            kept.append(chunk)
            kept_tokens.append(tokens)
            per_document[chunk.document_id] = document_count + 1
            per_section[section_key] = section_count + 1

            if limit is not None and len(kept) >= limit:
                break

        # Backfill: a cap must improve the MIX, never shrink the result set.
        if limit is not None and len(kept) < limit and deferred:
            take = deferred[: limit - len(kept)]
            stats.backfilled = len(take)
            kept.extend(take)

        result = kept + self._surviving_attachments(attached, {c.chunk_id for c in kept})
        stats.output_count = len(result)

        if stats.near_duplicates or stats.document_capped or stats.section_capped:
            logger.info(
                "Diversity: %d in -> %d out (near-dupes=%d, doc-capped=%d, "
                "section-capped=%d, backfilled=%d).",
                stats.input_count, stats.output_count, stats.near_duplicates,
                stats.document_capped, stats.section_capped, stats.backfilled,
            )
        return result, stats

    @staticmethod
    def _surviving_attachments(
        attached: Iterable[RetrievedChunk], surviving_ids: set[str],
    ) -> list[RetrievedChunk]:
        """Keep attached context only while the hit that pulled it in survives —
        the same rule the reranker applies, for the same reason: a caption whose
        figure was dropped is noise."""
        return [
            c for c in attached
            if not c.graph_parent_id or c.graph_parent_id in surviving_ids
        ]




