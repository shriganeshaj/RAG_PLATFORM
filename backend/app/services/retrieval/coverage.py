"""Keeping every required piece of a complex question in the final context.

Decomposing a comparison into one search per subject (see subqueries.py) is only
half the job. The candidate pool is then handed to a reranker that scores each
chunk against the WHOLE question and a trim to `top_k`, and either can quietly
undo the decomposition: every chunk about subject B can score a little lower than
every chunk about subject A and fall off the end, leaving an answer that confidently
discusses A and says nothing of B -- the failure the decomposition was meant to
prevent.

`select_with_coverage` is the trim that makes the guarantee: after ordering by
relevance it checks that each required sub-query still has a chunk, and swaps one
in for the weakest chunk that is not itself the only cover of something else.

Two safeguards keep the guarantee honest:

  * A chunk only counts as covering a sub-query if it is RELEVANT to it
    (`min_score`). Retrieval always returns its top-k whether or not anything
    relevant exists, so "B was retrieved" does not mean "evidence for B exists";
    forcing a junk chunk into the context for B would manufacture support out of
    noise. A sub-query with no relevant chunk is reported as uncovered instead,
    and the evidence manifest turns that into an explicit "no evidence found for B".

  * Attached context (graph / entity / neighbour nodes) is never ranked and never
    counted as coverage; it follows its parent, as in the reranker.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Optional, Sequence

from app.models.schemas import RetrievedChunk

ATTACHED_VIA = ("graph", "entity", "neighbor")


@dataclass
class CoverageReport:
    required: list[int] = field(default_factory=list)
    covered: list[int] = field(default_factory=list)
    uncovered: list[int] = field(default_factory=list)   # no relevant chunk exists in the pool
    swapped_in: list[str] = field(default_factory=list)  # chunk ids inserted to restore coverage
    best_score: dict[int, float] = field(default_factory=dict)

    def telemetry(self) -> dict:
        return {
            "required": self.required, "covered": self.covered, "uncovered": self.uncovered,
            "swapped_in": self.swapped_in,
            "best_score": {str(k): round(v, 4) for k, v in self.best_score.items()},
        }


def required_ids(chunks: Iterable[RetrievedChunk]) -> list[int]:
    """Every sub-query index any chunk is tagged with."""
    ids: set[int] = set()
    for c in chunks:
        ids.update(getattr(c, "subqueries", None) or [])
    return sorted(ids)


def select_with_coverage(
    ranked: Sequence[RetrievedChunk],
    limit: int,
    required: Optional[Sequence[int]] = None,
    reserve: Sequence[RetrievedChunk] = (),
    min_score: float = 0.0,
    rank_is_score: bool = False,
) -> tuple[list[RetrievedChunk], CoverageReport]:
    """Trim `ranked` (best first) to `limit` hits while keeping each required
    sub-query represented.

    `reserve` holds candidates that were ranked out earlier (for example dropped
    by the reranker's minimum-score filter). They are consulted ONLY to restore
    coverage of a sub-query that would otherwise have none.

    `min_score` is the relevance a chunk needs to count as covering. When the
    list carries no calibrated score (reranking off, scores are fused retrieval
    scores), pass `rank_is_score=True`: relevance is then taken as "among the top
    two chunks retrieved for that sub-query" and `min_score` is ignored.
    """
    ranked_hits = [c for c in ranked if c.retrieved_via not in ATTACHED_VIA]
    attached = [c for c in ranked if c.retrieved_via in ATTACHED_VIA]
    required = list(required) if required is not None else required_ids(list(ranked) + list(reserve))
    report = CoverageReport(required=list(required))

    if not required or limit <= 0:
        kept = ranked_hits[:limit] if limit > 0 else ranked_hits
        return _with_attached(kept, attached), report

    def relevant(chunk: RetrievedChunk, sub: int) -> bool:
        if sub not in (chunk.subqueries or []):
            return False
        if rank_is_score:
            return True
        return chunk.score >= min_score

    head = list(ranked_hits[:limit])
    in_head = {c.chunk_id for c in head}
    tail = ranked_hits[limit:] + [c for c in reserve if c.chunk_id not in {x.chunk_id for x in ranked_hits}]

    def covers(sub: int, pool: Sequence[RetrievedChunk]) -> list[RetrievedChunk]:
        return [c for c in pool if relevant(c, sub)]

    for sub in required:
        candidates = covers(sub, head)
        if candidates:
            continue
        # Look beyond the cut for the best relevant chunk for this sub-query.
        spare = [c for c in covers(sub, tail) if c.chunk_id not in in_head]
        if rank_is_score:
            spare = spare[:2]
        if not spare:
            report.uncovered.append(sub)
            continue
        best = max(spare, key=lambda c: c.score) if not rank_is_score else spare[0]

        # Evict the weakest head chunk that is not the sole cover of a required
        # sub-query. If every head chunk is load-bearing, grow the head by one:
        # a context one chunk longer is better than a hole.
        victim = None
        for candidate in reversed(head):
            other_covers = {
                s for s in required
                if s != sub and relevant(candidate, s)
                and not any(relevant(o, s) for o in head if o.chunk_id != candidate.chunk_id)
            }
            own_cover = sub in (candidate.subqueries or []) and relevant(candidate, sub)
            if not other_covers and not own_cover:
                victim = candidate
                break
        if victim is not None:
            head.remove(victim)
            in_head.discard(victim.chunk_id)
        head.append(best)
        in_head.add(best.chunk_id)
        report.swapped_in.append(best.chunk_id)

    # Restore relevance order (the swapped-in chunks were appended).
    order = {c.chunk_id: i for i, c in enumerate(list(ranked_hits) + list(tail))}
    head.sort(key=lambda c: order.get(c.chunk_id, 10**9))

    for sub in required:
        hits = covers(sub, head)
        if hits:
            report.covered.append(sub)
            report.best_score[sub] = max(c.score for c in hits)
        elif sub not in report.uncovered:
            report.uncovered.append(sub)
    return _with_attached(head, attached), report


def _with_attached(hits: list[RetrievedChunk], attached: list[RetrievedChunk]) -> list[RetrievedChunk]:
    """Re-attach context whose parent survived (the reranker's rule)."""
    surviving = {c.chunk_id for c in hits}
    return hits + [a for a in attached if not a.graph_parent_id or a.graph_parent_id in surviving]
