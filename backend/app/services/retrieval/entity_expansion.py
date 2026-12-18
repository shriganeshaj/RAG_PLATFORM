"""
Entity Expansion: after search, pull in OTHER chunks that mention the SAME
corroborated entities as the top hits — the retrieval-time payoff of the
knowledge graph built during ingestion (see app/services/ingestion/
entity_service.py).

Where GraphExpander (graph_expansion.py) adds a hit's STRUCTURAL neighbours
(its caption, the table a sentence references — all within the same
document), this adds its SEMANTIC neighbours: other passages, possibly in
entirely different documents, that discuss the same organization, person,
etc. the hit does. This is the actual "GraphRAG" payoff of extracting
entities: a question about a company can pull in what a DIFFERENT document
said about it, even if that document's own text never matched the query.

Only entities mentioned at least entity_expansion_min_mention_count times are
expanded through — a single passing mention has no cross-document value to
expand to, and expanding through it would just add noise.
"""
from __future__ import annotations

from typing import Optional

from app.core.config import get_settings
from app.core.logger import get_logger
from app.db.metadata_store import MetadataStore
from app.models.schemas import RetrievedChunk

logger = get_logger(__name__)


class EntityExpander:
    def __init__(self, metadata_store: MetadataStore, settings=None):
        self.metadata_store = metadata_store
        self.settings = settings or get_settings()

    def expand(
        self, results: list[RetrievedChunk], limit: Optional[int] = None,
        allowed_document_ids=None,
    ) -> tuple[list[RetrievedChunk], list[dict]]:
        """Return (results + entity-linked nodes, trace records).

        A metadata store without `expand_via_entities` (a substituted or
        older store) has no entity graph to walk — degrades to plain search,
        not a crash, the same convention GraphExpander.expand() follows.
        """
        if not results or not hasattr(self.metadata_store, "expand_via_entities"):
            return results, []

        budget = (
            limit if limit is not None
            else getattr(self.settings, "entity_expansion_max_nodes", 0)
        )
        if budget <= 0:
            return results, []

        # Same "only the top N hits" seed window graph_expansion_from_top_n
        # already uses — a weak hit's entity connections are as much noise as
        # its structural ones would be.
        seeds = results[: max(1, getattr(self.settings, "graph_expansion_from_top_n", 3))]
        seed_ids = [c.chunk_id for c in seeds]
        existing = {c.chunk_id for c in results}
        min_mentions = getattr(self.settings, "entity_expansion_min_mention_count", 2)

        scope_kwargs = {}
        if allowed_document_ids is not None:
            # A pre-filter, not a post-filter: expansion is exactly the stage
            # that reaches into OTHER documents of the collection, which is where
            # a document-level restriction matters most.
            scope_kwargs["document_ids"] = sorted(allowed_document_ids)
        expanded_nodes = self.metadata_store.expand_via_entities(
            node_ids=seed_ids, min_mention_count=min_mentions,
            limit=budget, exclude_ids=existing, **scope_kwargs,
        )
        if not expanded_nodes:
            return results, []

        score_by_id = {c.chunk_id: c.score for c in seeds}
        damping = getattr(self.settings, "entity_expansion_score_damping", 0.4)

        added: list[RetrievedChunk] = []
        trace: list[dict] = []
        for node, entity_name, source_id in expanded_nodes:
            parent_score = score_by_id.get(source_id, seeds[0].score)
            expanded = RetrievedChunk(
                **node.model_dump(),
                score=round(float(parent_score) * damping, 6),
                retrieved_via="entity",
                graph_parent_id=source_id,
                # Reuses graph_rel_type rather than adding a new field —
                # _block_header renders it identically to a structural edge
                # label, just prefixed so a reader can tell the two apart.
                graph_rel_type=f"entity:{entity_name}",
            )
            added.append(expanded)
            trace.append({
                "node_id": node.chunk_id,
                "node_type": node.node_type.value,
                "entity": entity_name,
                "from_chunk_id": source_id,
                "score": expanded.score,
            })

        logger.info(
            "Entity expansion added %d node(s) via %s.",
            len(added), ", ".join(sorted({t["entity"] for t in trace})),
        )
        return results + added, trace
