"""
Ingestion pipeline, in two phases:

    parse (structure extraction)
      -> PHASE 1  chunk text + tables -> embed -> index -> mark READY
      -> PHASE 2  vision (describe every figure) -> embed -> index
      -> relationship graph (spans both phases)

The split exists because vision dominates: ~8s per figure, and a 428-page book
yielded 317 of them, so a single-phase pipeline left the document unsearchable
for ~10 minutes. Indexing the prose and tables first makes it answerable in
~90 seconds, with figures arriving progressively afterwards.

Status and live per-stage progress are written back so the dashboard can show
which stage is running rather than an opaque "processing".

The single most important property here is that a figure or a table becomes a
*first-class node* — embedded, keyword-indexed, and linked to its caption and
surrounding prose — rather than being dropped on the floor or flattened into
garbled text, which is what a text-only PDF extractor does with both.
"""
from __future__ import annotations

import hashlib
import time
from typing import Callable, Optional

from app.core.logger import get_logger
from app.services import cancellation

from app.core.config import get_settings
from app.core.llm_client import embed_texts
from app.db.asset_store import AssetStore, get_asset_store
from app.db.metadata_store import MetadataStore
from app.db.vector_store import VectorStore
from app.models.schemas import Chunk, Document, DocumentStatus, NodeType, new_id
from app.services.ingestion.chunker import chunk_text
from app.services.ingestion.structure import PrepStats, finalize_chunks, pages_for_chunk, prepare_document
from app.services.ingestion.document_model import DocumentNode, ParsedDocument
from app.services.ingestion.entity_service import (
    clone_entities_for_document,
    extract_entities_for_document,
)
from app.services.ingestion.graph_builder import build_relations
from app.services.ingestion.limits import enforce_parsed_limits, public_error
from app.services.ingestion.parsers import parse_document_structured
from app.services.progress import get_progress_tracker
from app.services.retrieval.retrieval_cache import invalidate_collection_cache
from app.services.retrieval.document_router import build_profile_from_embeddings
from app.services.ingestion.table_service import (
    build_image_index_text,
    build_table_index_text,
    build_table_markdown,
    split_table_nodes,
    summarize_table,
)
from app.services.ingestion.vision_service import VisionService, get_vision_service
from app.telemetry import EventType, track_event, track_exception

logger = get_logger(__name__)


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class IngestionService:
    def __init__(
        self,
        metadata_store: MetadataStore,
        vector_store: VectorStore,
        asset_store: Optional[AssetStore] = None,
        vision_service: Optional[VisionService] = None,
    ):
        self.metadata_store = metadata_store
        self.vector_store = vector_store
        self.asset_store = asset_store or get_asset_store()
        self.vision_service = vision_service or get_vision_service()
        self.settings = get_settings()

    def ingest(self, file_path: str, filename: str, document_id: str, collection_id: str) -> None:
        # Live progress, so a multi-minute ingestion reports which stage it is on
        # rather than sitting on `status="processing"` indistinguishably from a
        # hang. Keyed by document_id so the UI can match it to the table row.
        progress = get_progress_tracker()
        progress.start(
            document_id, "ingestion", filename, stage="parsing", collection_id=collection_id,
            document_id=document_id,
        )
        try:
            logger.info("Starting ingestion for document: %s (collection: %s)", document_id, collection_id)

            progress.stage(document_id, "parsing", detail="extracting text, tables and figures")
            parsed = parse_document_structured(file_path, filename, self.settings)
            enforce_parsed_limits(parsed, self.settings)
            logger.info(
                "Parsed document %s into %d node(s) across %d page(s): %s",
                document_id, len(parsed.nodes), parsed.page_count, parsed.counts(),
            )
            # Clean the parse (running headers, page numbers, soft hyphens) and
            # cut it into structure-bounded units before anything is chunked.
            progress.stage(document_id, "cleaning", detail="removing headers/footers, detecting structure")
            self._prep_stats = prepare_document(parsed, self.settings)
            self._prep_stats.log(document_id)

            if not parsed.nodes:
                progress.finish(document_id, "failed", "No extractable content found.")
                self.metadata_store.update_document_status(
                    document_id, DocumentStatus.FAILED,
                    error="No extractable content found in document.",
                )
                return

            # ── PHASE 1: everything that needs no LLM call ────────────────
            # Text and tables are indexed and the document is marked READY
            # BEFORE the figures are described. Vision is the dominant cost of a
            # figure-heavy document (~8s per figure; a 428-page book yielded
            # 317, i.e. ~8 minutes), and blocking the whole document on it meant
            # nothing in it was searchable for the entire time. Splitting the
            # phases takes time-to-first-query from ~10 minutes to ~90 seconds.
            progress.stage(document_id, "chunking", detail="splitting text, linearizing tables")
            node_chunks, reserved = self._build_text_and_table_chunks(
                parsed, document_id, collection_id
            )
            chunks = [c for _, produced in node_chunks for c in produced]
            figure_count = parsed.counts().get(NodeType.IMAGE.value, 0)

            if not chunks and not figure_count:
                progress.finish(document_id, "failed", "No indexable content after splitting.")
                self.metadata_store.update_document_status(
                    document_id, DocumentStatus.FAILED,
                    error="Document produced no indexable content after splitting.",
                )
                return

            if chunks:
                logger.info(
                    "Phase 1: indexing %d text/table node(s) for document %s...",
                    len(chunks), document_id,
                )
                # "embedding" then "indexing" are separate stages so the UI can
                # show them as separate steps (embedding is the slow, countable
                # part; indexing is the write that makes the document searchable).
                progress.stage(
                    document_id, "embedding", total=len(chunks),
                    detail=f"{len(chunks)} node(s) — searchable as soon as indexing finishes",
                )
                self._index(chunks, progress, document_id)

                # Searchable now. Figures are still to come, and the progress
                # panel keeps reporting them, but every question the prose and
                # tables can answer is already answerable.
                self.metadata_store.update_document_status(
                    document_id, DocumentStatus.READY,
                    page_count=parsed.page_count, chunk_count=len(chunks),
                    modality_counts=self._chunk_counts(chunks),
                )
                # New content changes what every query over this collection should
                # find; a cached result computed before it must not outlive it.
                invalidate_collection_cache(collection_id)

            # ── PHASE 2: figures ──────────────────────────────────────────
            if figure_count:
                progress.stage(
                    document_id, "describing figures", total=figure_count,
                    detail=f"{figure_count} figure(s) — one vision call each",
                )
                self.vision_service.describe_nodes(
                    parsed.nodes, on_progress=lambda: progress.advance(document_id)
                )

                image_node_chunks = self._build_image_chunks(
                    parsed, document_id, collection_id, reserved
                )
                image_chunks = [c for _, produced in image_node_chunks for c in produced]
                if image_chunks:
                    progress.stage(
                        document_id, "indexing figures", total=len(image_chunks),
                        detail=f"{len(image_chunks)} figure(s)",
                    )
                    self._index(image_chunks, progress, document_id, write_stage="writing figure indexes")
                node_chunks.extend(image_node_chunks)
                chunks.extend(image_chunks)

            if not chunks:
                progress.finish(document_id, "failed", "No indexable content produced.")
                self.metadata_store.update_document_status(
                    document_id, DocumentStatus.FAILED,
                    error="Document produced no indexable content after splitting.",
                )
                return

            # --- Relationship graph ------------------------------------------
            # Built last, over BOTH phases: the edges that matter most
            # (caption_of, references) link prose to figures, so they can only
            # be resolved once the figures exist.
            progress.stage(document_id, "linking", detail="building the relationship graph")
            relations = build_relations(node_chunks, document_id)
            self.metadata_store.add_relations(relations)

            # --- Entity/relation extraction (optional, off by default) ------
            # A second, semantic graph on top of the structural one above.
            # Isolated from the rest of ingestion: a failure here must never
            # flip an otherwise fully-indexed, READY document to FAILED.
            if self.settings.entity_extraction_enabled:
                progress.stage(document_id, "extracting entities", detail="entities & relations")
                try:
                    entity_count, _relation_count = extract_entities_for_document(
                        node_chunks, document_id, collection_id, self.metadata_store, self.settings,
                        on_progress=lambda: progress.advance(document_id),
                        vector_store=self.vector_store,
                    )
                    self.metadata_store.update_entity_stats(document_id, entity_count, time.time())
                except Exception:  # noqa: BLE001 — entity extraction is enrichment, never a hard requirement
                    logger.exception(
                        "Entity extraction failed for document %s; the document's index is unaffected.",
                        document_id,
                    )

            counts = self._chunk_counts(chunks)
            logger.info(
                "Ingestion completed for document %s: %s, %d edge(s).",
                document_id, counts, len(relations),
            )
            progress.finish(document_id, "done")

            self.metadata_store.update_document_status(
                document_id, DocumentStatus.READY,
                page_count=parsed.page_count, chunk_count=len(chunks),
                modality_counts=counts,
            )
            invalidate_collection_cache(collection_id)
            track_event(EventType.DOCUMENT_PROCESSED, {
                "document_id": document_id,
                "collection_id": collection_id,
                "status": DocumentStatus.READY.value,
                "page_count": parsed.page_count,
                "chunk_count": len(chunks),
                "relation_count": len(relations),
                **{f"{k}_nodes": v for k, v in counts.items()},
            })
        except Exception as exc:  # noqa: BLE001 — surface any failure to the dashboard
            if isinstance(exc, cancellation.JobCancelled):
                progress.finish(document_id, "cancelled", "Stopped by user.")
                self.metadata_store.update_document_status(
                    document_id, DocumentStatus.FAILED, error="Stopped by user."
                )
                return
            from app.services.ingestion.recovery import INTERRUPTED_MESSAGE, interrupted_by_shutdown

            if interrupted_by_shutdown(exc):
                # The server was restarting under this job: say so, in the same words the
                # startup sweep uses, instead of a RuntimeError the user cannot act on.
                logger.warning("Ingestion of %s was interrupted by a server shutdown.", document_id)
                progress.finish(document_id, "failed", INTERRUPTED_MESSAGE)
                self.metadata_store.update_document_status(
                    document_id, DocumentStatus.FAILED, error=INTERRUPTED_MESSAGE
                )
                return
            logger.exception("Ingestion failed for document %s", document_id)
            progress.finish(document_id, "failed", public_error(exc))
            self.metadata_store.update_document_status(
                document_id, DocumentStatus.FAILED, error=public_error(exc)
            )
            # Ingestion failures are invisible to request analytics: the upload
            # request already returned 200 long before this ran.
            track_event(EventType.DOCUMENT_PROCESSED, {
                "document_id": document_id,
                "collection_id": collection_id,
                "status": DocumentStatus.FAILED.value,
            })
            track_exception(exc, endpoint="ingestion")

    def clone_from(
        self, source_document: Document, document_id: str, collection_id: str, filename: str
    ) -> None:
        """Reuse an already-ingested document's index instead of re-parsing.

        Triggered when an upload's content hash matches a READY document
        elsewhere (any collection) that was ingested under the CURRENT
        ingestion_pipeline_version (see app.core.config). Copies its nodes,
        vectors, assets and graph edges onto fresh ids — skipping parsing,
        vision description and embedding entirely, which is the ~90% of
        ingestion time this exists to avoid paying twice for.
        """
        progress = get_progress_tracker()
        progress.start(
            document_id, "ingestion", filename, stage="reusing matching upload",
            collection_id=collection_id, document_id=document_id,
        )
        try:
            logger.info(
                "Cloning document %s from source %s (identical content already indexed).",
                document_id, source_document.id,
            )
            source_nodes = self.metadata_store.list_nodes(document_id=source_document.id)
            if not source_nodes:
                raise RuntimeError("Matched source document has no indexed content to reuse.")

            progress.stage(document_id, "copying nodes", total=len(source_nodes))
            id_map: dict[str, str] = {}
            new_chunks: list[Chunk] = []
            for node in source_nodes:
                new_node_id = new_id("chunk")
                id_map[node.chunk_id] = new_node_id
                cloned = node.model_copy(update={
                    "chunk_id": new_node_id,
                    "document_id": document_id,
                    "collection_id": collection_id,
                })
                if cloned.node_type == NodeType.IMAGE and cloned.asset_path:
                    data = self.asset_store.read(cloned.asset_path)
                    if data:
                        ext = cloned.asset_path.rsplit(".", 1)[-1] if "." in cloned.asset_path else "png"
                        cloned.asset_path = self.asset_store.save(document_id, new_node_id, data, ext)
                    else:
                        # Source asset missing on disk — degrade to the
                        # description text only, same as any other figure
                        # whose bytes were never saved.
                        cloned.asset_path = None
                new_chunks.append(cloned)
                progress.advance(document_id)

            progress.stage(document_id, "copying vectors", total=1)
            vectors_by_id = self.vector_store.get_embeddings([n.chunk_id for n in source_nodes])
            embeddings = [vectors_by_id.get(n.chunk_id) for n in source_nodes]
            if any(e is None for e in embeddings):
                raise RuntimeError("Source document's stored vectors are incomplete; cannot clone safely.")
            self.vector_store.add(new_chunks, embeddings, self.settings.embedding_version)
            self.metadata_store.add_chunks_to_fts(new_chunks)
            self.metadata_store.add_nodes(new_chunks)
            # A clone is a full document in its own right, so it needs its own
            # routing profile — otherwise a cloned document would be invisible
            # to the router while its source was routable.
            self._write_document_profile(new_chunks, embeddings)
            progress.advance(document_id)

            progress.stage(document_id, "linking", detail="copying the relationship graph")
            source_relations = self.metadata_store.list_relations(source_document.id)
            remapped = [
                (id_map[src], id_map[dst], rel_type, weight, document_id)
                for src, dst, rel_type, weight in source_relations
                if src in id_map and dst in id_map
            ]
            self.metadata_store.add_relations(remapped)

            # --- Entity data (optional, off by default) ---------------------
            # Reuses the source's already-extracted entities/relations via
            # RESOLUTION only (no LLM calls) — see entity_service.
            # clone_entities_for_document. Isolated in its own try/except:
            # entity data is enrichment, so a failure here must never fail an
            # otherwise-successful clone.
            if self.settings.entity_extraction_enabled and source_document.entity_count > 0:
                progress.stage(document_id, "linking entities", detail="reusing extracted entities")
                try:
                    entity_count, _relation_count = clone_entities_for_document(
                        source_document.id, document_id, collection_id, id_map,
                        self.metadata_store, self.settings, vector_store=self.vector_store,
                    )
                    self.metadata_store.update_entity_stats(document_id, entity_count, time.time())
                except Exception:  # noqa: BLE001 — entity data is enrichment, never a hard requirement
                    logger.exception(
                        "Entity clone failed for document %s; the document's index is unaffected.",
                        document_id,
                    )

            counts = {
                "text": source_document.text_count,
                "table": source_document.table_count,
                "image": source_document.image_count,
            }
            progress.finish(document_id, "done")
            self.metadata_store.update_document_status(
                document_id, DocumentStatus.READY,
                page_count=source_document.page_count, chunk_count=len(new_chunks),
                modality_counts=counts,
            )
            invalidate_collection_cache(collection_id)
            logger.info(
                "Cloned document %s from %s: %d node(s), %d edge(s) — "
                "skipped parsing/vision/embedding.",
                document_id, source_document.id, len(new_chunks), len(remapped),
            )
            track_event(EventType.DOCUMENT_PROCESSED, {
                "document_id": document_id,
                "collection_id": collection_id,
                "status": DocumentStatus.READY.value,
                "page_count": source_document.page_count,
                "chunk_count": len(new_chunks),
                "relation_count": len(remapped),
                "cloned_from": source_document.id,
                **{f"{k}_nodes": v for k, v in counts.items()},
            })
        except Exception as exc:  # noqa: BLE001 — surface any failure to the dashboard
            if isinstance(exc, cancellation.JobCancelled):
                progress.finish(document_id, "cancelled", "Stopped by user.")
                self.metadata_store.update_document_status(
                    document_id, DocumentStatus.FAILED, error="Stopped by user."
                )
                return
            logger.exception("Clone ingestion failed for document %s", document_id)
            progress.finish(document_id, "failed", public_error(exc))
            self.metadata_store.update_document_status(
                document_id, DocumentStatus.FAILED, error=public_error(exc)
            )
            track_event(EventType.DOCUMENT_PROCESSED, {
                "document_id": document_id,
                "collection_id": collection_id,
                "status": DocumentStatus.FAILED.value,
            })
            track_exception(exc, endpoint="ingestion_clone")

    # -- Node assembly ------------------------------------------------------

    def _build_text_and_table_chunks(
        self, parsed: ParsedDocument, document_id: str, collection_id: str
    ) -> tuple[list[tuple[DocumentNode, list[Chunk]]], dict[int, int]]:
        """Phase 1: chunk everything that needs no LLM call.

        Text nodes are split by the configured chunker; tables are never split —
        a half table answers nothing, and both are already sized to fit a
        context window.

        Also RESERVES one reading-order position per figure and returns that map
        (`id(node) -> position`). Reserving up front is what lets figures be
        indexed later without their node_index landing after all the prose:
        node_index drives the next/prev graph edges and summarization order, so
        appending figures at the end would quietly scramble both.
        """
        out: list[tuple[DocumentNode, list[Chunk]]] = []
        reserved: dict[int, int] = {}
        position = 0

        for node in parsed.nodes:
            produced: list[Chunk] = []

            if node.node_type == NodeType.TEXT:
                stats = getattr(self, "_prep_stats", None) or PrepStats()
                texts = finalize_chunks(
                    chunk_text(
                        node.text, self.settings.chunk_size, self.settings.chunk_overlap,
                        strategy=self.settings.chunk_strategy,
                    ),
                    self.settings.chunk_size,
                    int(getattr(self.settings, "chunk_min_tokens", 120)), stats,
                )
                for text in texts:
                    chunk = self._new_chunk(node, document_id, collection_id, text, position)
                    if node.page_marks:
                        chunk.page_number, chunk.page_end = pages_for_chunk(node, text)
                    produced.append(chunk)
                    position += 1

            elif node.node_type == NodeType.TABLE:
                # A table that fits stays whole; one that does not is cut into
                # row groups that each repeat the header (see split_table_nodes).
                for part in split_table_nodes(node, self.settings):
                    chunk = self._build_table_chunk(part, document_id, collection_id, position)
                    if chunk is not None:
                        produced.append(chunk)
                        position += 1

            elif node.node_type == NodeType.IMAGE:
                reserved[id(node)] = position
                position += 1

            if produced:
                out.append((node, produced))
        return out, reserved

    def _build_image_chunks(
        self, parsed: ParsedDocument, document_id: str, collection_id: str,
        reserved: dict[int, int],
    ) -> list[tuple[DocumentNode, list[Chunk]]]:
        """Phase 2: chunk figures, once vision has described them.

        A node whose type flipped from IMAGE to TEXT during vision (the
        page-transcription fallback — see vision_service.py) is chunked as
        TEXT here instead: one chunk, reusing this node's single reserved
        position rather than splitting it with the normal chunker, which
        would need renumbering every later Phase-2 node's reserved slot too.
        """
        out: list[tuple[DocumentNode, list[Chunk]]] = []
        for node in parsed.nodes:
            if id(node) not in reserved:
                continue
            position = reserved[id(node)]
            if node.node_type == NodeType.TEXT:
                chunk = self._new_chunk(node, document_id, collection_id, node.text, position)
                out.append((node, [chunk]))
                continue
            if node.node_type != NodeType.IMAGE:
                continue
            chunk = self._build_image_chunk(node, document_id, collection_id, position)
            if chunk is not None:
                out.append((node, [chunk]))
        return out

    def _index(
        self, chunks: list[Chunk], progress=None, job_id: str = "",
        write_stage: str = "indexing",
    ) -> None:
        """Embed and write one set of chunks into all three indexes."""
        if not chunks:
            return
        embeddings = self._embed_with_cache(
            chunks,
            on_progress=(lambda n: progress.advance(job_id, n)) if progress else None,
        )
        if progress:
            progress.stage(
                job_id, write_stage,
                detail="writing the vector, keyword and node indexes",
            )
        self.vector_store.add(chunks, embeddings, self.settings.embedding_version)
        self.metadata_store.add_chunks_to_fts(chunks)
        # The node store is written last of the three so a crash mid-index
        # cannot leave a node record advertising a vector that isn't there.
        self.metadata_store.add_nodes(chunks)
        self._write_document_profile(chunks, embeddings)

    def _write_document_profile(
        self, chunks: list[Chunk], embeddings: list[list[float]],
    ) -> None:
        """Record the document-level representation used by query routing.

        Computed here because this is the one place the chunk embeddings
        already exist in memory — deriving the centroid later would mean
        reading every vector back out of the index for no benefit.

        Best-effort: a document that indexed successfully must not be marked
        FAILED because its routing profile could not be written. A missing
        profile only means the document is never ROUTED to, and routing is an
        optimisation that falls back to searching everything.
        """
        if not chunks or not embeddings:
            return
        try:
            document = self.metadata_store.get_document(chunks[0].document_id)
            profile = build_profile_from_embeddings(
                document_id=chunks[0].document_id,
                collection_id=chunks[0].collection_id,
                embeddings=[e for e in embeddings if e],
                embedding_version=self.settings.embedding_version,
                tenant_id=getattr(document, "tenant_id", "default") if document else "default",
                title=getattr(document, "filename", "") if document else "",
                section_paths=[c.section_path for c in chunks],
            )
            if profile is None:
                return
            self.metadata_store.upsert_document_profile(**profile)
        except Exception:  # noqa: BLE001 — routing profiles are never load-bearing
            logger.warning(
                "Could not write the routing profile for document %s.",
                chunks[0].document_id, exc_info=True,
            )

    def _new_chunk(
        self, node: DocumentNode, document_id: str, collection_id: str,
        text: str, position: int,
    ) -> Chunk:
        return Chunk(
            chunk_id=new_id("chunk"),
            document_id=document_id,
            collection_id=collection_id,
            page_number=node.page_number,
            text=text,
            node_type=node.node_type,
            node_index=position,
            section_path=node.section_path,
            parva=node.part,
            section_no=node.section_no,
            page_end=node.page_end,
            caption=node.caption,
            bbox=list(node.bbox) if node.bbox else None,
        )

    def _build_table_chunk(
        self, node: DocumentNode, document_id: str, collection_id: str, position: int
    ) -> Optional[Chunk]:
        markdown = build_table_markdown(node, self.settings)
        if not markdown.strip():
            return None
        summary = summarize_table(node, markdown, self.settings)
        index_text = build_table_index_text(node, markdown, summary, self.settings)
        chunk = self._new_chunk(node, document_id, collection_id, index_text, position)
        # The full markdown is kept alongside the (possibly truncated) indexed
        # blob so the UI and the LLM always get the complete table.
        chunk.table_markdown = markdown
        return chunk

    def _build_image_chunk(
        self, node: DocumentNode, document_id: str, collection_id: str, position: int
    ) -> Optional[Chunk]:
        index_text = build_image_index_text(node)
        if not index_text:
            # Nothing searchable came out of this figure — no description, no
            # caption, no surrounding prose. Indexing it could only ever produce
            # false positives, so drop it (and don't keep its bytes either).
            logger.debug("Dropping figure on page %s: nothing searchable.", node.page_number)
            return None

        chunk = self._new_chunk(node, document_id, collection_id, index_text, position)
        if node.image_bytes:
            chunk.asset_path = self.asset_store.save(
                document_id, chunk.chunk_id, node.image_bytes, node.image_ext,
            )
        return chunk

    @staticmethod
    def _chunk_counts(chunks: list[Chunk]) -> dict[str, int]:
        counts = {t.value: 0 for t in NodeType}
        for chunk in chunks:
            counts[chunk.node_type.value] += 1
        return counts

    # -- Embedding ----------------------------------------------------------

    def _embed_with_cache(
        self, chunks: list[Chunk], on_progress: Optional[Callable[[int], None]] = None
    ) -> list[list[float]]:
        """Reuse previously-computed embeddings for chunk text seen before
        (e.g. re-uploading the same document, or shared boilerplate text
        across documents), scoped to the current embedding_version so a
        model swap never reuses a stale/wrong-dimension vector. Only chunks
        whose exact text is new to the cache actually hit the embedding
        endpoint."""
        version = self.settings.embedding_version
        hashes = [_text_hash(c.text) for c in chunks]
        cached = self.metadata_store.get_cached_embeddings(hashes, version)

        missing_indices = [i for i, h in enumerate(hashes) if h not in cached]
        missing_embeddings: list[list[float]] = []
        if missing_indices:
            # Embedded in slices rather than one call so progress can be
            # reported: the endpoint takes one text per request, so a large
            # document is hundreds of round-trips and a single opaque call would
            # look stalled for minutes. The slice is a multiple of the
            # concurrency so fan-out is unaffected.
            slice_size = max(1, getattr(self.settings, "ingest_embed_concurrency", 8) * 8)
            for start in range(0, len(missing_indices), slice_size):
                window = missing_indices[start : start + slice_size]
                missing_embeddings.extend(embed_texts([chunks[i].text for i in window]))
                if on_progress is not None:
                    on_progress(len(window))
            self.metadata_store.cache_embeddings([
                (hashes[i], version, emb) for i, emb in zip(missing_indices, missing_embeddings)
            ])

        # Cache hits never touched the network, so count them at once.
        if on_progress is not None and cached:
            on_progress(len(chunks) - len(missing_indices))

        embeddings: list[Optional[list[float]]] = [None] * len(chunks)
        for i, emb in zip(missing_indices, missing_embeddings):
            embeddings[i] = emb
        for i, h in enumerate(hashes):
            if h in cached:
                embeddings[i] = cached[h]

        if cached:
            logger.info(
                "Embedding cache: reused %d/%d chunk(s), embedded %d new.",
                len(chunks) - len(missing_indices), len(chunks), len(missing_indices),
            )
        return embeddings
