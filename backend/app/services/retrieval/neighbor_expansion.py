"""
Parent / neighbour expansion: give a retrieved chunk back its surroundings.

Chunking splits a document into retrievable windows, which is what makes
retrieval work and also what breaks answers: the sentence that defines a term
sits in chunk C while the sentence that uses it sits in chunk D, and retrieving
D alone yields an answer that is technically grounded and practically useless.

    Document
     └── Section
          ├── Chunk B   <- pulled in as context
          ├── Chunk C   <- the hit
          ├── Chunk D   <- pulled in as context
          └── Chunk E

This is distinct from the pre-existing `GraphExpander`, which follows TYPED
edges (a caption for its figure, a reference to its target). That answers "what
explains this node?"; this answers "what was next to it?" — sequential
adjacency, which no typed edge records. They compose: a figure can arrive with
both its caption (graph) and the paragraph that introduced it (neighbour).

Three bounds, all configurable, because unbounded expansion is just "send the
whole document" and would undo retrieval entirely:

  * only the top `parent_expansion_from_top_n` hits are expanded
  * at most `parent_expansion_max_nodes` neighbours in total
  * at most `parent_expansion_token_budget` tokens of added text

Neighbours enter with `retrieved_via="neighbor"` and a damped score, so they can
never outrank the hit that pulled them in, and so every downstream stage
(reranking, diversity, evidence assembly, the context block header) can tell
attached context from a genuine match.
"""
from __future__ import annotations

from typing import Optional

from app.core.config import get_settings
from app.core.logger import get_logger
from app.core.tokens import count_tokens
from app.models.schemas import NodeType, RetrievedChunk

logger = get_logger(__name__)


class NeighborExpander:
    def __init__(self, metadata_store, settings=None):
        self.metadata_store = metadata_store
        self.settings = settings or get_settings()

    def expand(
        self, chunks: list[RetrievedChunk], allowed_types: Optional[list[NodeType]] = None,
    ) -> tuple[list[RetrievedChunk], list[dict]]:
        """Append reading-order neighbours of the strongest hits.

        Returns (chunks + neighbours, expansion_records). The records are plain
        dicts so a caller can drop them straight into a trace span, matching
        what GraphExpander already returns.
        """
        if not chunks:
            return chunks, []
        if not hasattr(self.metadata_store, "get_neighbor_nodes"):
            # A substituted/partial store need not implement this; absence
            # means no expansion, never a crash (the convention this codebase
            # already uses for optional store capabilities).
            return chunks, []

        window = int(getattr(self.settings, "neighbor_window", 1) or 0)
        from_top_n = int(getattr(self.settings, "parent_expansion_from_top_n", 3) or 0)
        max_nodes = int(getattr(self.settings, "parent_expansion_max_nodes", 4) or 0)
        token_budget = int(getattr(self.settings, "parent_expansion_token_budget", 1200) or 0)
        damping = float(getattr(self.settings, "parent_expansion_score_damping", 0.4))
        if window <= 0 or from_top_n <= 0 or max_nodes <= 0:
            return chunks, []

        anchors_source = [c for c in chunks if c.retrieved_via not in ("graph", "entity", "neighbor")]
        anchors = anchors_source[:from_top_n]
        if not anchors:
            return chunks, []

        try:
            neighbours_by_anchor = self.metadata_store.get_neighbor_nodes(
                [(c.document_id, c.node_index) for c in anchors], window=window,
            )
        except Exception:  # noqa: BLE001 — expansion is enrichment, never fatal
            logger.warning("Neighbour expansion lookup failed; continuing without it.", exc_info=True)
            return chunks, []

        present_ids = {c.chunk_id for c in chunks}
        allowed = {t.value if hasattr(t, "value") else str(t) for t in (allowed_types or [])}
        added: list[RetrievedChunk] = []
        records: list[dict] = []
        tokens_used = 0

        for anchor in anchors:
            if len(added) >= max_nodes:
                break
            for node in neighbours_by_anchor.get((anchor.document_id, anchor.node_index), []):
                if len(added) >= max_nodes:
                    break
                if node.chunk_id in present_ids:
                    continue
                if allowed and node.node_type.value not in allowed:
                    # A hard modality filter is an explicit caller instruction;
                    # expansion must not smuggle other modalities past it.
                    continue
                cost = count_tokens(node.display_text)
                if token_budget and tokens_used + cost > token_budget:
                    logger.debug(
                        "Neighbour expansion stopped at the %d-token budget.", token_budget
                    )
                    break
                neighbour = RetrievedChunk(
                    **node.model_dump(),
                    score=round(anchor.score * damping, 6),
                    retrieved_via="neighbor",
                    graph_parent_id=anchor.chunk_id,
                    graph_rel_type=(
                        "previous_chunk" if node.node_index < anchor.node_index else "next_chunk"
                    ),
                )
                added.append(neighbour)
                present_ids.add(node.chunk_id)
                tokens_used += cost
                records.append({
                    "node_id": node.chunk_id,
                    "parent_id": anchor.chunk_id,
                    "rel_type": neighbour.graph_rel_type,
                    "document_id": node.document_id,
                    "node_index": node.node_index,
                    "tokens": cost,
                    "via": "neighbor",
                })

        if added:
            logger.info(
                "Neighbour expansion added %d node(s) (%d tokens) around the top %d hit(s).",
                len(added), tokens_used, len(anchors),
            )
        return chunks + added, records
