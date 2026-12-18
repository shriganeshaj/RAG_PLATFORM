"""
Relationship Expansion: after search, pull in the nodes the hits depend on.

Search scores nodes independently, but meaning is not independent. A table
matches a query on its column headers and arrives as a naked grid; the caption
that says what was measured and the paragraph that states the units are
separate nodes that matched nothing. Expansion walks the relationship graph
from the top hits and adds those structural companions back.

Three properties keep this from turning into context bloat:
  - only the top N hits are expanded (a weak hit's neighbours are noise),
  - edges are traversed strongest-first (caption before mere adjacency),
  - added nodes are scored as a damped fraction of the hit that pulled them in,
    so they sort below real hits and a reranker can still drop them.
"""
from __future__ import annotations

from typing import Optional

from app.core.config import get_settings
from app.core.logger import get_logger
from app.db.metadata_store import MetadataStore
from app.models.schemas import RetrievedChunk

logger = get_logger(__name__)


class GraphExpander:
    def __init__(self, metadata_store: MetadataStore, settings=None):
        self.metadata_store = metadata_store
        self.settings = settings or get_settings()

    def expand(
        self, results: list[RetrievedChunk], limit: Optional[int] = None,
        allowed_types: Optional[list] = None,
    ) -> tuple[list[RetrievedChunk], list[dict]]:
        """Return (results + neighbours, trace records).

        `allowed_types` mirrors an explicit modality filter from the caller.
        Expansion must honour it: a request for "tables only" that came back
        with a table's caption paragraph attached would silently break the
        constraint the caller asked for.

        The trace records name every added node and the edge it came in on, so
        a reader of the trace can tell a retrieved figure from an inferred one.
        """
        # A metadata store without `neighbors` has no graph to walk — a
        # substituted or older store must degrade to plain search, not crash.
        if not results or not hasattr(self.metadata_store, "neighbors"):
            return results, []

        budget = (
            limit if limit is not None
            else getattr(self.settings, "graph_expansion_max_nodes", 0)
        )
        if budget <= 0:
            return results, []

        seeds = results[: max(1, getattr(self.settings, "graph_expansion_from_top_n", 3))]
        seed_ids = [c.chunk_id for c in seeds]
        existing = {c.chunk_id for c in results}

        neighbours = self.metadata_store.neighbors(
            node_ids=seed_ids,
            rel_types=getattr(self.settings, "graph_expansion_rel_type_list", None),
            # Over-fetch when a modality filter will discard some of them, so a
            # constrained expansion still fills its budget where it can.
            limit=budget * 3 if allowed_types else budget,
            exclude_ids=existing,
        )
        if allowed_types:
            permitted = set(allowed_types)
            neighbours = [n for n in neighbours if n[0].node_type in permitted][:budget]
        if not neighbours:
            return results, []

        score_by_id = {c.chunk_id: c.score for c in seeds}
        damping = getattr(self.settings, "graph_expansion_score_damping", 0.5)

        added: list[RetrievedChunk] = []
        trace: list[dict] = []
        for node, rel_type, source_id in neighbours:
            parent_score = score_by_id.get(source_id, seeds[0].score)
            expanded = RetrievedChunk(
                **node.model_dump(),
                score=round(float(parent_score) * damping, 6),
                retrieved_via="graph",
                graph_parent_id=source_id,
                graph_rel_type=rel_type,
            )
            added.append(expanded)
            trace.append({
                "node_id": node.chunk_id,
                "node_type": node.node_type.value,
                "rel_type": rel_type,
                "from_chunk_id": source_id,
                "score": expanded.score,
            })

        logger.info(
            "Graph expansion added %d node(s) via %s.",
            len(added), ", ".join(sorted({t["rel_type"] for t in trace})),
        )
        return results + added, trace
