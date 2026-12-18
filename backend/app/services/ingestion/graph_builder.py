"""
Relationship extraction: turn a parsed document's layout into typed edges.

A retrieved table is close to useless on its own — "| 12.4 | 8.1 |" answers
nothing without the caption naming its columns and the paragraph explaining
what was measured. Chunking destroys that adjacency; this module records it
explicitly so retrieval can put it back (see retrieval/graph_expansion.py).

Edge vocabulary, strongest first:
  caption_of  (1.0) the text that captions a figure/table  <-> that figure/table
  references  (0.9) prose saying "see Table 3"             <-> the node captioned Table 3
  context_of  (0.7) the prose printed around a figure      <-> that figure
  next / prev (0.3) reading-order adjacency

Edges are stored once and traversed in both directions at query time, so
retrieving either end can surface the other.
"""
from __future__ import annotations

import re
from typing import Iterable, Optional

from app.core.logger import get_logger
from app.models.schemas import Chunk, NodeType
from app.services.ingestion.document_model import (
    DocumentNode,
    caption_reference_key,
    extract_references,
)

logger = get_logger(__name__)

REL_CAPTION_OF = "caption_of"
REL_REFERENCES = "references"
REL_CONTEXT_OF = "context_of"
REL_NEXT = "next"
REL_PREV = "prev"

WEIGHTS = {
    REL_CAPTION_OF: 1.0,
    REL_REFERENCES: 0.9,
    REL_CONTEXT_OF: 0.7,
    REL_NEXT: 0.3,
    REL_PREV: 0.3,
}

# A relation tuple as the metadata store wants it.
Relation = tuple[str, str, str, float, str]

NodeChunks = tuple[DocumentNode, list[Chunk]]


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip().lower()


def build_relations(node_chunks: list[NodeChunks], document_id: str) -> list[Relation]:
    """Derive every edge for one document.

    `node_chunks` pairs each parsed node with the chunk(s) it produced — a text
    node may split into several chunks, while a table or figure is always
    exactly one.
    """
    relations: list[Relation] = []
    seen: set[tuple[str, str, str]] = set()

    def add(src: str, dst: str, rel: str) -> None:
        if src == dst:
            return
        key = (src, dst, rel)
        if key in seen:
            return
        seen.add(key)
        relations.append((src, dst, rel, WEIGHTS[rel], document_id))

    # Flat reading-order view: every chunk with the node it came from.
    flat: list[tuple[Chunk, DocumentNode]] = [
        (chunk, node) for node, chunks in node_chunks for chunk in chunks
    ]
    flat.sort(key=lambda pair: pair[0].node_index)

    _add_adjacency(flat, add)
    _add_caption_and_context(node_chunks, flat, add)
    _add_cross_references(node_chunks, flat, add)

    logger.info(
        "Built %d relationship edge(s) across %d node(s) for document %s.",
        len(relations), len(flat), document_id,
    )
    return relations


def _add_adjacency(flat: list[tuple[Chunk, DocumentNode]], add) -> None:
    """Reading-order edges. Weak, but they are the only thing connecting a
    figure to its surroundings when a document has no captions at all."""
    for (current, _), (following, _) in zip(flat, flat[1:]):
        add(current.chunk_id, following.chunk_id, REL_NEXT)
        add(following.chunk_id, current.chunk_id, REL_PREV)


def _add_caption_and_context(
    node_chunks: list[NodeChunks], flat: list[tuple[Chunk, DocumentNode]], add
) -> None:
    """Link each figure/table to the text that captions and surrounds it."""
    text_chunks = [(c, n) for c, n in flat if c.node_type == NodeType.TEXT]

    for node, chunks in node_chunks:
        if node.node_type == NodeType.TEXT or not chunks:
            continue
        target = chunks[0]

        # caption_of — the text chunk that literally prints this node's caption.
        caption_key = _normalize(node.caption)[:60]
        if caption_key:
            for chunk, _ in text_chunks:
                if chunk.page_number != node.page_number:
                    continue
                if caption_key in _normalize(chunk.text):
                    add(chunk.chunk_id, target.chunk_id, REL_CAPTION_OF)
                    break

        # context_of — the prose printed immediately around it. Matched by
        # content overlap with the text the parser captured next to the node,
        # which survives chunking (a page-adjacency rule would not).
        context = _normalize(node.surrounding_text)
        if context:
            for chunk, _ in text_chunks:
                if chunk.page_number != node.page_number:
                    continue
                if _shares_a_run(context, _normalize(chunk.text)):
                    add(chunk.chunk_id, target.chunk_id, REL_CONTEXT_OF)


def _shares_a_run(context: str, chunk_text: str, run: int = 40) -> bool:
    """True when the two strings share a substantial literal run.

    Cheap proxy for "this chunk contains some of the text printed next to the
    figure" that tolerates the chunker having cut the passage anywhere.
    """
    if not context or not chunk_text:
        return False
    if len(context) <= run:
        return context in chunk_text
    # Sample a few windows rather than scanning every offset.
    step = max(run, len(context) // 6)
    for start in range(0, len(context) - run + 1, step):
        if context[start:start + run] in chunk_text:
            return True
    return False


def _add_cross_references(
    node_chunks: list[NodeChunks], flat: list[tuple[Chunk, DocumentNode]], add
) -> None:
    """Link prose that says "see Table 3" to the node captioned "Table 3".

    This is the edge that makes a body-text hit able to pull in the exact
    figure it is talking about, even from a different page.
    """
    # Reference key ("table:3") -> the chunk holding that captioned node.
    by_key: dict[str, str] = {}
    for node, chunks in node_chunks:
        if node.node_type == NodeType.TEXT or not chunks:
            continue
        key = caption_reference_key(node.caption)
        if key and key not in by_key:
            by_key[key] = chunks[0].chunk_id
    if not by_key:
        return

    for chunk, _ in flat:
        if chunk.node_type != NodeType.TEXT:
            continue
        for key in extract_references(chunk.text):
            target = by_key.get(key)
            if target:
                add(chunk.chunk_id, target, REL_REFERENCES)
