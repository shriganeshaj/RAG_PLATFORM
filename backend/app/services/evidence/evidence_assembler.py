"""
Evidence assembly: turns a reranked list of RetrievedChunk into the canonical
EvidenceSet (list[EvidenceItem]) that answer planning, grounded generation,
claim extraction/verification, and citation alignment all reason over.

Deliberately positioned AFTER reranking, not inside retrieval/reranking
themselves: RetrievedChunk stays exactly what it was — retrieval and
reranking are untouched — and EvidenceItem is a one-way, additive view built
on top, so a change here can never regress the existing (well-tested)
retrieval/rerank pipeline. See app.models.schemas.EvidenceItem's docstring
for the full rationale.

Responsibilities (module docstring, not restated per-method):
  1. Deduplicate by chunk_id (a chunk should never appear twice; belt-and-
     braces against an upstream fusion/expansion bug producing one).
  2. Optionally collapse near-duplicate CONTENT (EVIDENCE_COMPRESSION_ENABLED)
     — two chunks that paraphrase the same fact are still two citable
     sources, so compression merges related_evidence_ids rather than
     discarding the weaker one's provenance.
  3. Cap to EVIDENCE_MAX_ITEMS (already relevance-ordered by rerank).
  4. Assign stable per-request evidence_ids (E1, E2, ...).
  5. Translate RetrievedChunk.graph_parent_id (a chunk_id) into
     EvidenceItem.parent_evidence_id (an evidence_id), and link parent<->child
     via related_evidence_ids so a table and its caption travel together.
  6. Attach entity references, when available, the same lazy/optional way
     GenerationService does (see _entities_for_chunks there) — never touches
     the real metadata store unless entity_extraction_enabled is on.
"""
from __future__ import annotations

from typing import Optional

from app.core.config import get_settings
from app.core.logger import get_logger
from app.models.schemas import EntityRef, EvidenceItem, RetrievedChunk

logger = get_logger(__name__)


def _normalized(text: str) -> str:
    return " ".join((text or "").split()).lower()


class EvidenceAssembler:
    def __init__(self, settings=None, metadata_store=None):
        self.settings = settings or get_settings()
        # Lazy/optional, same rationale as GenerationService._metadata_store:
        # constructing this service must never touch the real metadata store
        # for callers/tests that never enable entity_extraction_enabled.
        self._metadata_store = metadata_store

    def assemble(self, chunks: list[RetrievedChunk]) -> list[EvidenceItem]:
        if not chunks:
            return []

        deduped = self._dedupe(chunks)
        capped = deduped[: self.settings.evidence_max_items]
        if len(capped) < len(deduped):
            logger.info(
                "Evidence assembly capped %d candidate(s) to evidence_max_items=%d.",
                len(deduped), self.settings.evidence_max_items,
            )

        evidence_id_by_chunk_id = {
            c.chunk_id: f"E{i}" for i, c in enumerate(capped, start=1)
        }
        entities_by_chunk = self._entities_for_chunks(capped)

        items: list[EvidenceItem] = []
        for chunk in capped:
            evidence_id = evidence_id_by_chunk_id[chunk.chunk_id]
            parent_evidence_id = (
                evidence_id_by_chunk_id.get(chunk.graph_parent_id)
                if chunk.graph_parent_id else None
            )
            items.append(EvidenceItem(
                evidence_id=evidence_id,
                chunk_id=chunk.chunk_id,
                document_id=chunk.document_id,
                page_number=chunk.page_number,
                document_name=getattr(chunk, "document_name", "") or "",
                page_end=chunk.page_end or 0,
                subqueries=list(getattr(chunk, "subqueries", None) or []),
                node_type=chunk.node_type,
                section_path=chunk.section_path,
                caption=chunk.caption,
                content=chunk.display_text,
                source_type=chunk.node_type.value,
                retrieval_score=chunk.score,
                rerank_score=chunk.score,
                retrieval_method=chunk.retrieved_via,
                parent_evidence_id=parent_evidence_id,
                asset_path=chunk.asset_path,
                table_markdown=chunk.table_markdown,
                entities=entities_by_chunk.get(chunk.chunk_id, []),
            ))

        self._link_related(items)
        return items

    def _dedupe(self, chunks: list[RetrievedChunk]) -> list[RetrievedChunk]:
        """Drop exact chunk_id repeats, then (only if EVIDENCE_COMPRESSION_
        ENABLED) collapse chunks whose normalized display text is identical,
        keeping the first (highest-ranked) occurrence of each."""
        seen_ids: set[str] = set()
        by_id: list[RetrievedChunk] = []
        for c in chunks:
            if c.chunk_id in seen_ids:
                continue
            seen_ids.add(c.chunk_id)
            by_id.append(c)

        if not getattr(self.settings, "evidence_compression_enabled", False):
            return by_id

        seen_content: set[str] = set()
        deduped: list[RetrievedChunk] = []
        dropped = 0
        for c in by_id:
            key = _normalized(c.display_text)
            if key and key in seen_content:
                dropped += 1
                continue
            if key:
                seen_content.add(key)
            deduped.append(c)
        if dropped:
            logger.info("Evidence compression collapsed %d near-duplicate chunk(s).", dropped)
        return deduped

    @staticmethod
    def _link_related(items: list[EvidenceItem]) -> None:
        by_id = {it.evidence_id: it for it in items}
        for item in items:
            parent = by_id.get(item.parent_evidence_id) if item.parent_evidence_id else None
            if parent is None:
                continue
            if item.evidence_id not in parent.related_evidence_ids:
                parent.related_evidence_ids.append(item.evidence_id)
            if parent.evidence_id not in item.related_evidence_ids:
                item.related_evidence_ids.append(parent.evidence_id)

    def _entities_for_chunks(self, chunks: list[RetrievedChunk]) -> dict[str, list[EntityRef]]:
        """Mirrors GenerationService._entities_for_chunks exactly: batched,
        fails soft to {}, and never constructs the real metadata store unless
        entity_extraction_enabled is on."""
        if not getattr(self.settings, "entity_extraction_enabled", False):
            return {}
        try:
            if self._metadata_store is None:
                from app.db.metadata_store import get_metadata_store
                self._metadata_store = get_metadata_store()
            return self._metadata_store.get_entities_for_nodes([c.chunk_id for c in chunks])
        except Exception:  # noqa: BLE001 — evidence must still assemble without entity refs
            logger.warning("Failed to fetch entity references for evidence assembly.", exc_info=True)
            return {}


_evidence_assembler: Optional[EvidenceAssembler] = None


def get_evidence_assembler() -> EvidenceAssembler:
    global _evidence_assembler
    if _evidence_assembler is None:
        _evidence_assembler = EvidenceAssembler()
    return _evidence_assembler
