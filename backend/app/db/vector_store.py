"""
Vector store adapter. This is the ONLY file that needs to change to swap
the vector DB. Callers only depend on the VectorStore interface (add, search).

This implementation uses ChromaDB, which provides native metadata filtering
and automatic persistence, avoiding the need for a separate pickle file
and manual over-fetching/post-filtering.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from pathlib import Path
from typing import Optional, Protocol

import chromadb
from chromadb.config import Settings
import numpy as np

# ChromaDB's telemetry client logs noisy ERRORs ("capture() takes 1 positional
# argument...") from a posthog version mismatch, even with telemetry disabled.
# It is harmless; silence that logger so it doesn't pollute the app logs.
logging.getLogger("chromadb.telemetry").setLevel(logging.CRITICAL)

from app.core.logger import get_logger
from app.db.metadata_normalization import normalize_id, validate_filter
from app.models.schemas import Chunk, NodeType, RetrievedChunk

logger = get_logger(__name__)


class VectorStore(Protocol):
    def add(
        self, chunks: list[Chunk], embeddings: list[list[float]],
        embedding_version: str,
    ) -> None: ...

    def search(
        self, query_embedding: list[float], top_k: int,
        collection_id: str, document_id: Optional[str] = None,
        embedding_version: Optional[str] = None,
        node_types: Optional[list] = None,
        document_ids: Optional[list[str]] = None,
    ) -> list[RetrievedChunk]: ...

    def delete_document(self, document_id: str) -> None: ...

    def delete_collection(self, collection_id: str) -> None: ...

    def get_embeddings(self, chunk_ids: list[str]) -> dict[str, list[float]]: ...


#: Chroma collection holding every vector regardless of tenant/collection —
#: the layout this store used before index partitioning. Still read (and still
#: written when partitioning is disabled) so an existing deployment keeps
#: answering without a migration; see `_partition_for` and
#: scripts/migrate_vector_partitions.py.
LEGACY_COLLECTION = "rag_collection"

#: Prefix for a partition's Chroma collection name. Chroma restricts names to
#: [a-zA-Z0-9][a-zA-Z0-9._-]{1,61}[a-zA-Z0-9], which a raw collection_id +
#: embedding_version pair cannot be guaranteed to satisfy (the embedding
#: version contains '/' and '@'), so the name is a hash and the human-readable
#: identity lives in the partition's Chroma metadata instead.
PARTITION_PREFIX = "kb_"


def partition_name(collection_id: str, embedding_version: str) -> str:
    """Physical index name for one (knowledge base, embedding version) pair.

    Both components are in the key, for different reasons:

      * `collection_id` is the retrieval isolation boundary. Putting it in the
        index NAME rather than in a `where` filter is what makes the hot query
        path filter-free — see ChromaVectorStore.search.
      * `embedding_version` is a correctness boundary. Vectors from two
        different models are not comparable, and separating them physically
        means a model swap can never silently return garbage matches; the new
        model's partition simply starts empty.
    """
    digest = hashlib.sha1(
        f"{normalize_id(collection_id)}|{embedding_version or ''}".encode("utf-8")
    ).hexdigest()[:32]
    return f"{PARTITION_PREFIX}{digest}"


def hnsw_metadata(settings) -> dict:
    """Build the Chroma collection metadata that configures the HNSW index.

    `hnsw:construction_ef` and `hnsw:M` are applied at index BUILD time; changing
    them on an existing collection requires a rebuild. `hnsw:search_ef` applies
    per query and can be raised on a live collection to improve recall now.
    """
    return {
        "hnsw:space": settings.hnsw_space,
        "hnsw:construction_ef": settings.hnsw_construction_ef,
        "hnsw:M": settings.hnsw_m,
        "hnsw:search_ef": settings.hnsw_search_ef,
    }


def build_where(
    collection_id: Optional[str],
    document_id: Optional[str] = None,
    embedding_version: Optional[str] = None,
    node_types: Optional[list] = None,
    document_ids: Optional[list[str]] = None,
) -> Optional[dict]:
    """Assemble a Chroma `where` filter. Chroma requires an explicit `$and`
    when more than one condition is present, so a single condition is returned
    bare and multiple are wrapped. Returns None when no condition applies at
    all — a partitioned query whose scope is entirely expressed by the index it
    is running against, which must be sent with no `where` key rather than an
    empty one (see ChromaVectorStore.search for why that distinction is the
    whole point of partitioning).

    `node_types` is a HARD modality filter and is only ever passed when the
    caller explicitly asked for one (e.g. "search tables only" in the UI).
    Query-inferred modality preference is applied as a soft boost after fusion
    instead — a hard filter there would drop the prose that explains a figure,
    which is usually the better answer.
    """
    conditions: list[dict] = []
    if collection_id:
        conditions.append({"collection_id": collection_id})
    if document_id:
        conditions.append({"document_id": document_id})
    if document_ids:
        # A caller's authorized document set. Only sent when that set is small
        # (see RetrievalService._dense_scope): the filter costs O(matched
        # vectors), which is cheap for a handful of documents and is exactly the
        # cost the per-collection partitioning exists to avoid for a whole
        # collection.
        conditions.append({"document_id": {"$in": list(document_ids)}})
    if embedding_version:
        conditions.append({"embedding_version": embedding_version})
    if node_types:
        values = [t.value if hasattr(t, "value") else str(t) for t in node_types]
        conditions.append({"node_type": {"$in": values}})
    if not conditions:
        return None
    return conditions[0] if len(conditions) == 1 else {"$and": conditions}


class ChromaVectorStore:
    """
    ChromaDB vector store adapter using inner product / cosine similarity.
    Provides native metadata filtering for efficient collection-level querying.
    """

    def __init__(
        self, db_dir: str, index_metadata: Optional[dict] = None,
        partitioned: bool = False, default_embedding_version: str = "",
    ):
        self.db_dir = Path(db_dir)
        self.db_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        # (partition name, sorted document ids) -> vectors matched; see _doc_share. Cleared on any write.
        self._doc_counts: dict = {}
        self.search_stats = {"overfetch": 0, "overfetch_fallback": 0, "filtered": 0, "unfiltered": 0}

        # Initialize persistent client
        self.client = chromadb.PersistentClient(
            path=str(self.db_dir),
            settings=Settings(anonymized_telemetry=False)
        )

        # HNSW index config. "ip" space + L2-normalized vectors == cosine.
        # For a NEW collection these params build the index; for an EXISTING one
        # Chroma keeps the original build params, so we still push search_ef
        # (a query-time knob) to lift recall without a rebuild.
        self._index_metadata = index_metadata or {"hnsw:space": "ip"}
        self.collection = self.client.get_or_create_collection(
            name=LEGACY_COLLECTION,
            metadata=self._index_metadata,
        )
        self._ensure_search_ef(self._index_metadata.get("hnsw:search_ef"))

        # ── Index partitioning ────────────────────────────────────────────
        # One physical Chroma collection per (collection_id, embedding_version)
        # instead of one shared index filtered by metadata at query time.
        #
        # This is a LATENCY fix with a security dividend, both measured/argued
        # rather than assumed:
        #
        #   Latency. Chroma 0.5.5 answers a metadata-filtered query by scanning
        #   the matched set, not by traversing HNSW: measured on this
        #   deployment's own index (6,504 vectors), an unfiltered top-20 query
        #   takes 4.5 ms while the identical query with
        #   where={"collection_id": ..., "embedding_version": ...} takes 966 ms
        #   — and the cost tracks the size of the MATCHED set (6,045 matched ->
        #   503 ms; 444 matched -> 101 ms; 0 matched -> 65 ms), i.e. it grows
        #   linearly with the corpus. Moving the two filters into the index
        #   name removes them from the query, so the hot path is pure HNSW.
        #
        #   Security. A partition physically cannot return another knowledge
        #   base's vectors, so cross-tenant retrieval stops depending on a
        #   filter being remembered at every call site.
        #
        # Partitions are lazily created and cached in-process; `_partitions`
        # holds Chroma collection handles, not vectors.
        self._partitioned = bool(partitioned)
        self._default_embedding_version = default_embedding_version
        self._partitions: dict[str, object] = {}

        # Two more collections, same client/on-disk store: entity embeddings
        # for phase 2's semantic cross-document dedup. Kept separate from
        # `collection` because they have a different metadata shape
        # (collection_id + entity_type, not document/node/version) and a
        # different unit of identity (one row per ENTITY, not per chunk).
        # Reusing the already-open PersistentClient (rather than opening a
        # second one at the same chroma_db_dir) avoids the file-lock
        # contention two PersistentClients on one SQLite-backed store would risk.
        #
        # TWO collections, not one, because a single "name + context"
        # embedding does not work: measured live against BGE-M3, topic
        # similarity in the context dominates cosine similarity over name
        # identity — "Acme Corp announced an acquisition" vs "Acme Corp
        # announced a product launch" scored LOWER (0.71) than two DIFFERENT
        # companies both discussing an acquisition (0.79). Splitting the
        # signal lets entity_service.py gate on name similarity first (the
        # real identity signal) and use context only as a floor to catch the
        # "two different people literally named John Smith" case, rather than
        # letting topic drift sink a legitimate same-entity match.
        self.entity_name_collection = self.client.get_or_create_collection(
            name="entity_name_index", metadata=self._index_metadata,
        )
        self.entity_context_collection = self.client.get_or_create_collection(
            name="entity_context_index", metadata=self._index_metadata,
        )

        metadata = self._index_metadata
        logger.info(
            "Vector store ready (HNSW: space=%s, M=%s, construction_ef=%s, search_ef=%s).",
            metadata.get("hnsw:space"), metadata.get("hnsw:M"),
            metadata.get("hnsw:construction_ef"), metadata.get("hnsw:search_ef"),
        )

    # -- Partition management ----------------------------------------------

    def _effective_version(self, embedding_version: Optional[str]) -> str:
        """The embedding version a call should be partitioned under.

        Callers that predate versioning pass None; they mean "whatever this
        deployment is currently configured for", which is the version the store
        was constructed with — not "a separate, version-less partition".
        """
        return embedding_version or self._default_embedding_version

    def _partition_for(
        self, collection_id: str, embedding_version: Optional[str], create: bool,
    ):
        """Return the partition handle for one knowledge base, or None.

        `create=False` (the read path) never creates an index: a missing
        partition means this knowledge base has not been written under the
        partitioned layout, which is exactly the signal `search` needs to fall
        back to the legacy shared index.
        """
        if not self._partitioned or not collection_id:
            return None
        name = partition_name(collection_id, self._effective_version(embedding_version))
        cached = self._partitions.get(name)
        if cached is not None:
            return cached
        with self._lock:
            cached = self._partitions.get(name)
            if cached is not None:
                return cached
            try:
                if create:
                    metadata = dict(self._index_metadata)
                    # Human-readable identity for the hashed name, so a
                    # partition can be attributed without a lookup table.
                    metadata["kb_collection_id"] = normalize_id(collection_id)
                    metadata["kb_embedding_version"] = self._effective_version(embedding_version)
                    handle = self.client.get_or_create_collection(name=name, metadata=metadata)
                else:
                    handle = self.client.get_collection(name=name)
            except Exception:  # noqa: BLE001 — absent partition on the read path
                return None
        # Outside the lock: _ensure_search_ef does its own Chroma call and must
        # not hold the store lock while doing it.
        self._ensure_search_ef(self._index_metadata.get("hnsw:search_ef"), handle)
        self._partitions[name] = handle
        return handle

    def list_partitions(self) -> list[dict]:
        """Every partition currently on disk, with its identity and size.

        Used by the migration script and by /api/health to show whether a
        deployment is actually serving from partitions or still falling back to
        the legacy shared index.
        """
        out: list[dict] = []
        for collection in self.client.list_collections():
            name = getattr(collection, "name", "")
            if not name.startswith(PARTITION_PREFIX):
                continue
            metadata = dict(getattr(collection, "metadata", None) or {})
            out.append({
                "name": name,
                "collection_id": metadata.get("kb_collection_id", ""),
                "embedding_version": metadata.get("kb_embedding_version", ""),
                "count": collection.count(),
            })
        return sorted(out, key=lambda p: p["collection_id"])

    def _ensure_search_ef(self, search_ef, target=None) -> None:
        """Best-effort raise of query-time search_ef on an existing collection.
        Non-fatal: build-time params (M, construction_ef) still need a re-index.

        `hnsw:space` is stripped before the modify call: Chroma rejects any
        metadata update that carries a distance function ("Changing the
        distance function of a collection once it is created is not
        supported"), even when the value is unchanged. Passing the metadata
        through verbatim therefore made EVERY search_ef update fail — silently,
        because the failure is swallowed below — so the configured HNSW_SEARCH_EF
        never actually reached an existing index.
        """
        if not search_ef:
            return
        target = target if target is not None else self.collection
        try:
            current = {
                key: value for key, value in dict(target.metadata or {}).items()
                if key != "hnsw:space"
            }
            if current.get("hnsw:search_ef") != search_ef:
                current["hnsw:search_ef"] = search_ef
                target.modify(metadata=current)
        except Exception as exc:  # noqa: BLE001 — never block startup on this
            logger.debug("Could not update hnsw:search_ef on existing collection: %s", exc)

    @staticmethod
    def _normalize(vectors: np.ndarray) -> list[list[float]]:
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        norms[norms == 0] = 1e-12
        normalized = vectors / norms
        return normalized.tolist()

    def add(
        self, chunks: list[Chunk], embeddings: list[list[float]],
        embedding_version: str,
    ) -> None:
        if not chunks:
            return

        vecs = np.array(embeddings, dtype="float32")
        normalized_embeddings = self._normalize(vecs)

        ids = []
        metadatas = []
        documents = []

        for chunk in chunks:
            # Normalize id-like metadata on the way in so it matches the
            # equally-normalized filters used at query time.
            ids.append(normalize_id(chunk.chunk_id))
            documents.append(chunk.text)
            # Only short, filter-worthy fields go in Chroma metadata. The heavy
            # ones (full table markdown, asset path, bbox) live in the node
            # store and are hydrated onto the final result list, so the vector
            # index stays small and every retrieval source ends up equally
            # described regardless of which one found the node.
            metadatas.append({
                "document_id": normalize_id(chunk.document_id),
                "collection_id": normalize_id(chunk.collection_id),
                "page_number": chunk.page_number,
                "embedding_version": embedding_version,
                "node_type": chunk.node_type.value,
                "node_index": chunk.node_index,
                "section_path": chunk.section_path or "",
                "caption": chunk.caption or "",
            })

        logger.debug("Adding %d vectors to ChromaDB collection.", len(ids))
        # Group by knowledge base so one call can carry chunks from more than
        # one collection (the clone path does) without writing any of them into
        # the wrong partition.
        by_partition: dict[str, list[int]] = {}
        for index, chunk in enumerate(chunks):
            by_partition.setdefault(normalize_id(chunk.collection_id), []).append(index)

        for collection_id, positions in by_partition.items():
            target = self._partition_for(collection_id, embedding_version, create=True)
            if target is None:
                target = self.collection
            self._upsert_batched(
                target,
                [ids[i] for i in positions],
                [normalized_embeddings[i] for i in positions],
                [metadatas[i] for i in positions],
                [documents[i] for i in positions],
            )

    def _upsert_batched(self, target, ids, embeddings, metadatas, documents) -> None:
        self._doc_counts.clear()            # any write can change a document's share of its partition
        batch_size = self._max_upsert_batch_size()
        with self._lock:
            for start in range(0, len(ids), batch_size):
                end = start + batch_size
                target.upsert(
                    ids=ids[start:end],
                    embeddings=embeddings[start:end],
                    metadatas=metadatas[start:end],
                    documents=documents[start:end],
                )

    def _max_upsert_batch_size(self) -> int:
        """Chroma's SQLite-backed client rejects a single add/upsert call
        larger than a fixed limit (derived from SQLite's own parameter cap) —
        a large document's chunk count can exceed it in one call (a real
        failure hit in practice: "Batch size 6044 exceeds maximum batch size
        5461" on an unabridged book). Read dynamically rather than hardcode
        the number, since it depends on the installed Chroma/SQLite build."""
        try:
            return max(1, int(self.client.get_max_batch_size()))
        except Exception:  # noqa: BLE001 — a missing/changed API must not break ingestion
            logger.warning("Could not read Chroma's max batch size; falling back to 2000.")
            return 2000

    def get_embeddings(self, chunk_ids: list[str]) -> dict[str, list[float]]:
        """Fetch stored, already-normalized vectors by id, keyed by id.

        This is the core of document cloning: reusing an identical document's
        embeddings under new ids skips the embedding endpoint entirely, not
        just the per-text cache lookup `_embed_with_cache` already does.
        IDs with no stored vector (e.g. deleted concurrently) are simply
        absent from the returned dict rather than raising.
        """
        if not chunk_ids:
            return {}
        normalized_ids = [normalize_id(c) for c in chunk_ids]
        found: dict[str, list[float]] = {}
        with self._lock:
            for index in self._all_indexes():
                # Clone sources are looked up by id alone, and the caller does
                # not know which knowledge base (hence which partition) the
                # source document lives in — so every index is asked, stopping
                # as soon as all requested ids are accounted for.
                missing = [cid for cid in normalized_ids if cid not in found]
                if not missing:
                    break
                result = index.get(ids=missing, include=["embeddings"])
                ids = result.get("ids") or []
                embeddings = result.get("embeddings")
                if not ids or embeddings is None:
                    continue
                for cid, vec in zip(ids, embeddings):
                    found[cid] = list(vec)
        return found

    def search(
        self, query_embedding: list[float], top_k: int,
        collection_id: str, document_id: Optional[str] = None,
        embedding_version: Optional[str] = None,
        node_types: Optional[list] = None,
        document_ids: Optional[list[str]] = None,
    ) -> list[RetrievedChunk]:
        if document_ids is not None:
            document_ids = [normalize_id(d) for d in document_ids]
            if not document_ids:
                # "Authorized for nothing here": nothing, not an unscoped search.
                return []

        # Normalize the query vector for inner product to act as cosine similarity
        q = np.array([query_embedding], dtype="float32")
        q = self._normalize(q)[0]

        # Validate + normalize the filter so it matches normalized stored ids;
        # logs when a value changed (a likely cause of silent zero-result bugs).
        collection_id, document_id = validate_filter(collection_id, document_id)

        # A partition already IS the (collection_id, embedding_version) filter,
        # so those two conditions come out of the `where` clause entirely and
        # the common query — no document scope, no hard modality filter — runs
        # as an unfiltered HNSW search. Only the genuinely per-request
        # narrowings (a chosen document, an explicit "tables only") remain, and
        # they are scoped to one knowledge base's index rather than the corpus.
        target = self._partition_for(collection_id, embedding_version, create=False)
        if target is not None:
            # A document scope is the expensive query (Chroma scans the matched set, and concurrent
            # filtered queries queue behind each other: measured P50 300 ms vs 16 ms unfiltered, P99 2.4 s
            # at 8 concurrent). When the scope is a sizeable share of the partition, ask the index for
            # more neighbours and apply the SAME document restriction to what comes back.
            scoped = [document_id] if document_id else (document_ids or [])
            if scoped and not node_types:
                fast = self._overfetch_search(target, q, top_k, scoped)
                if fast is not None:
                    return fast
            where = build_where(None, document_id, None, node_types, document_ids)
        else:
            # Legacy shared index: every filter must be expressed, because the
            # index holds every knowledge base and every embedding version.
            # Filtering by embedding_version guarantees the query (current
            # model) only matches vectors produced by the same model —
            # preventing silent cross-model garbage retrieval after a model swap.
            target = self.collection
            where = build_where(collection_id, document_id, embedding_version, node_types, document_ids)

        logger.debug("Searching ChromaDB for top %d chunks (where: %s).", top_k, where)

        query_kwargs = dict(
            query_embeddings=[q],
            n_results=top_k,
            include=["documents", "metadatas", "distances"],
        )
        if where is not None:
            query_kwargs["where"] = where
        self.search_stats["filtered" if where is not None else "unfiltered"] += 1
        results = target.query(**query_kwargs)
        return self._results_to_chunks(results)

    def _doc_share(self, target, doc_ids: list[str]) -> tuple[int, int]:
        """(vectors in the partition that belong to `doc_ids`, vectors in the partition).

        The first call per (partition, documents) pays one metadata scan; the answer is kept until a write
        invalidates it (add / delete)."""
        key = (target.name, tuple(sorted(doc_ids)))
        total = target.count()
        cached = self._doc_counts.get(key)
        if cached is not None:
            return cached, total
        where = {"document_id": doc_ids[0]} if len(doc_ids) == 1 else {"document_id": {"$in": list(doc_ids)}}
        matched = len(target.get(where=where, include=[])["ids"])
        self._doc_counts[key] = matched
        return matched, total

    def _overfetch_search(self, target, q, top_k: int, doc_ids: list[str]) -> Optional[list[RetrievedChunk]]:
        """Document-scoped search without a metadata filter, or None to mean "use the exact filtered query".

        Fetch the `k_fetch` nearest vectors of the partition (pure HNSW), keep those in `doc_ids`, return the
        best `top_k`. If at least `top_k` members were found the result is the document's true top-k: a
        document vector closer than the k-th kept one would also be inside the fetched set. Fewer than
        `top_k` found -> fall back to the filtered query, so the caller never gets a thinner result than
        before. The restriction applied afterwards is the very same document set, and the partition (tenant /
        knowledge base) boundary is untouched; the caller's own scope check still runs on the result.

        Not used when the scope is tiny (the filter is cheap) or nearly the whole partition (nothing to
        gain), or when LLM-independent settings turn it off (`vector_doc_filter_mode = "filter"`)."""
        try:
            from app.core.config import get_settings

            settings = get_settings()
            mode = str(getattr(settings, "vector_doc_filter_mode", "auto")).lower()
            cap = int(getattr(settings, "vector_overfetch_max", 400))
            small = int(getattr(settings, "vector_overfetch_min_matched", 40))
        except Exception:  # noqa: BLE001
            mode, cap, small = "auto", 400, 40
        if mode == "filter":
            return None
        matched, total = self._doc_share(target, doc_ids)
        if matched == 0:
            return []
        if matched < small or total <= top_k:
            return None
        share = matched / total
        k_fetch = min(total, cap, max(top_k * 3, int(2 * top_k / share) + 1))
        if k_fetch >= 0.6 * total:
            return None                     # would read most of the partition anyway
        results = target.query(
            query_embeddings=[q], n_results=k_fetch, include=["documents", "metadatas", "distances"],
        )
        allowed = set(doc_ids)
        kept = [c for c in self._results_to_chunks(results) if c.document_id in allowed]
        if len(kept) >= top_k:
            self.search_stats["overfetch"] += 1
            return kept[:top_k]
        self.search_stats["overfetch_fallback"] += 1
        return None

    @staticmethod
    def _results_to_chunks(results) -> list[RetrievedChunk]:
        retrieved: list[RetrievedChunk] = []
        if not results["ids"] or not results["ids"][0]:
            return retrieved

        # Chroma returns batches of results (since we passed a list of 1 query, we take index 0)
        res_ids = results["ids"][0]
        res_docs = results["documents"][0]
        res_metas = results["metadatas"][0]
        res_dists = results["distances"][0]

        for chunk_id, text, meta, dist in zip(res_ids, res_docs, res_metas, res_dists):
            meta = meta or {}
            retrieved.append(
                RetrievedChunk(
                    chunk_id=chunk_id,
                    document_id=meta["document_id"],
                    collection_id=meta["collection_id"],
                    page_number=meta["page_number"],
                    text=text,
                    score=float(dist),
                    # Vectors indexed before multimodal support carry no
                    # node_type; they were text, so that is the right default.
                    node_type=NodeType(meta.get("node_type") or NodeType.TEXT.value),
                    node_index=int(meta.get("node_index") or 0),
                    section_path=meta.get("section_path") or "",
                    caption=meta.get("caption") or "",
                    retrieved_via="dense",
                )
            )

        return retrieved

    # -- Entity index (phase 2: semantic cross-document dedup) --------------
    # Two independent signals per entity, not one combined embedding — see
    # the entity_name_collection/entity_context_collection comment in
    # __init__ for why a single "name+context" vector doesn't work.

    def add_entity_embedding(
        self, entity_id: str, collection_id: str, entity_type: str,
        name_text: str, name_embedding: list[float],
        context_text: str, context_embedding: list[float],
    ) -> None:
        """Index one entity's NAME embedding (identity signal) and CONTEXT
        embedding (disambiguation signal) into their respective collections."""
        entity_id = normalize_id(entity_id)
        meta = [{"collection_id": normalize_id(collection_id), "entity_type": entity_type}]
        name_vec = self._normalize(np.array([name_embedding], dtype="float32"))
        context_vec = self._normalize(np.array([context_embedding], dtype="float32"))
        with self._lock:
            self.entity_name_collection.upsert(
                ids=[entity_id], embeddings=name_vec, metadatas=meta, documents=[name_text],
            )
            self.entity_context_collection.upsert(
                ids=[entity_id], embeddings=context_vec, metadatas=meta, documents=[context_text],
            )

    def search_entity_names(
        self, embedding: list[float], collection_id: str, entity_type: str, top_k: int = 5,
    ) -> list[tuple[str, float]]:
        """Nearest already-indexed entities by NAME similarity, same type and
        collection. Returns [(entity_id, similarity)], best match first.

        similarity = 1.0 - distance: Chroma's "ip" space reports distance as
        1 - inner_product for a query against L2-normalized vectors, and
        inner product IS cosine similarity for normalized vectors — verified
        empirically (identical vectors -> distance 0.0; vectors at cosine
        similarity 0.8 -> distance 0.2) rather than assumed.
        """
        return self._search_entity_collection(
            self.entity_name_collection, embedding, collection_id, entity_type, top_k,
        )

    def get_entity_context_embedding(self, entity_id: str) -> Optional[list[float]]:
        """Fetch one entity's stored CONTEXT embedding by id, for a direct
        cosine comparison against a name-match candidate's context — see
        entity_service._find_semantic_match. None if never indexed."""
        with self._lock:
            result = self.entity_context_collection.get(
                ids=[normalize_id(entity_id)], include=["embeddings"],
            )
        ids = result.get("ids") or []
        embeddings = result.get("embeddings")
        if not ids or embeddings is None:
            return None
        return list(embeddings[0])

    def _search_entity_collection(
        self, collection, embedding: list[float], collection_id: str, entity_type: str, top_k: int,
    ) -> list[tuple[str, float]]:
        if not embedding:
            return []
        q = np.array([embedding], dtype="float32")
        q = self._normalize(q)[0]
        where = {"$and": [
            {"collection_id": normalize_id(collection_id)},
            {"entity_type": entity_type},
        ]}
        with self._lock:
            results = collection.query(
                query_embeddings=[q], n_results=top_k, where=where, include=["distances"],
            )
        if not results["ids"] or not results["ids"][0]:
            return []
        return [
            (entity_id, 1.0 - float(dist))
            for entity_id, dist in zip(results["ids"][0], results["distances"][0])
        ]

    def delete_entity_embeddings_for_collection(self, collection_id: str) -> None:
        """Purge every indexed entity embedding for a collection. Called when
        the whole COLLECTION is deleted — unlike a single document delete,
        nothing can reference these entities anymore once their collection is
        gone, so (unlike the SQLite `entities` rows on a document-level
        delete) there is no reuse case left to preserve them for."""
        where = {"collection_id": normalize_id(collection_id)}
        with self._lock:
            self.entity_name_collection.delete(where=where)
            self.entity_context_collection.delete(where=where)

    def delete_document(self, document_id: str) -> None:
        """Remove all vectors for one document — the counterpart to add(),
        used when a document is deleted so vector storage doesn't grow
        unboundedly across deletes. document_id alone is a sufficient filter
        (ids are UUIDs, unique across collections).

        Every index is swept, not just the one the document is expected to be
        in: a delete that misses leaves retrievable vectors behind for content
        the operator believes is gone, which is worse than a slightly slower
        delete. This runs on the delete path only, never on a query.
        """
        self._doc_counts.clear()
        document_id = normalize_id(document_id)
        with self._lock:
            for target in self._all_indexes():
                target.delete(where={"document_id": document_id})

    def delete_collection(self, collection_id: str) -> None:
        """Remove all vectors for every document in a collection, and drop the
        collection's partitions entirely so no empty index is left behind."""
        self._doc_counts.clear()
        collection_id = normalize_id(collection_id)
        with self._lock:
            self.collection.delete(where={"collection_id": collection_id})
        for partition in self.list_partitions():
            if partition["collection_id"] != collection_id:
                continue
            with self._lock:
                try:
                    self.client.delete_collection(name=partition["name"])
                except Exception as exc:  # noqa: BLE001 — already gone is fine
                    logger.debug("delete partition %s: %s", partition["name"], exc)
                self._partitions.pop(partition["name"], None)

    def warm(self, max_partitions: int = 8, budget_s: float = 90.0) -> dict:
        """Load the HNSW index of the largest partitions into memory before the first user query.

        Measured on this deployment: the FIRST query against a partition took 1.2 s unfiltered
        and 4.5 s with a document filter (index load + filter scan), against 26 ms / 380 ms
        warm. A first question after a restart therefore sat on the retrieval timeout and
        retrieval fell back to BM25 only. One tiny unfiltered and one document-filtered query
        per partition moves that cost to startup. Best-effort and time-boxed: a failure here
        only means the first user pays the cold cost, as before.
        """
        started = time.perf_counter()
        warmed: list[dict] = []
        try:
            parts = sorted(self.list_partitions(), key=lambda p: -p["count"])
        except Exception:  # noqa: BLE001
            return {"warmed": 0, "error": True}
        for part in parts[:max_partitions]:
            if time.perf_counter() - started > budget_s or part["count"] <= 0:
                break
            t0 = time.perf_counter()
            try:
                handle = self.client.get_collection(name=part["name"])
                sample = handle.get(limit=1, include=["embeddings", "metadatas"])
                embeddings = sample.get("embeddings")
                if embeddings is None or len(embeddings) == 0:
                    continue
                vector = [float(x) for x in embeddings[0]]
                handle.query(query_embeddings=[vector], n_results=1)
                doc_id = ((sample.get("metadatas") or [{}])[0] or {}).get("document_id")
                if doc_id:
                    handle.query(query_embeddings=[vector], n_results=1, where={"document_id": doc_id})
                warmed.append({"partition": part["name"], "vectors": part["count"],
                               "ms": round((time.perf_counter() - t0) * 1000)})
            except Exception:  # noqa: BLE001
                logger.debug("warm-up of %s failed", part["name"], exc_info=True)
        return {"warmed": len(warmed), "partitions": warmed,
                "total_ms": round((time.perf_counter() - started) * 1000)}

    def _all_indexes(self) -> list:
        """The legacy shared index plus every partition. Callers hold `_lock`."""
        indexes = [self.collection]
        for collection in self.client.list_collections():
            name = getattr(collection, "name", "")
            if name.startswith(PARTITION_PREFIX):
                indexes.append(collection)
        return indexes

    def count(self) -> int:
        """Total stored vectors across every index — a cheap readiness signal
        for health checks."""
        with self._lock:
            return sum(index.count() for index in self._all_indexes())

    def recreate_collection(self) -> None:
        """Drop and recreate the collection with the configured HNSW build
        params (M, construction_ef). Required to apply build-time changes to an
        existing index — callers must re-embed all chunks afterwards."""
        self._doc_counts.clear()
        with self._lock:
            try:
                self.client.delete_collection(name="rag_collection")
            except Exception as exc:  # noqa: BLE001 — collection may not exist yet
                logger.debug("delete_collection during recreate: %s", exc)
            self.collection = self.client.get_or_create_collection(
                name="rag_collection", metadata=self._index_metadata,
            )
            logger.info("Recreated collection with HNSW params: %s", self._index_metadata)

    def version_stats(self) -> dict[str, int]:
        """Count stored vectors grouped by embedding_version, across every
        index. Vectors indexed before versioning was introduced report under
        '<unversioned>'."""
        counts: dict[str, int] = {}
        with self._lock:
            indexes = self._all_indexes()
        for index in indexes:
            with self._lock:
                result = index.get(include=["metadatas"])
            for meta in result.get("metadatas") or []:
                version = (meta or {}).get("embedding_version", "<unversioned>")
                counts[version] = counts.get(version, 0) + 1
        return counts

    # -- Migration ---------------------------------------------------------

    def migrate_collection_to_partition(
        self, collection_id: str, embedding_version: str, batch_size: int = 1000,
    ) -> int:
        """Copy one knowledge base's vectors out of the legacy shared index and
        into its partition. Returns the number of vectors written.

        Non-destructive by design: the legacy rows stay where they are, so a
        deployment can be rolled back to VECTOR_INDEX_PARTITIONED=false without
        having lost anything, and re-running is a no-op-shaped upsert rather
        than a duplicate. Stored embeddings are reused verbatim — the migration
        never calls the embedding endpoint.
        """
        self._doc_counts.clear()
        collection_id = normalize_id(collection_id)
        target = self._partition_for(collection_id, embedding_version, create=True)
        if target is None:
            raise RuntimeError(
                "Partitioning is disabled on this store; construct it with "
                "partitioned=True (VECTOR_INDEX_PARTITIONED) before migrating."
            )
        where = build_where(collection_id, None, embedding_version, None)
        with self._lock:
            source = self.collection.get(
                where=where, include=["embeddings", "metadatas", "documents"],
            )
        ids = source.get("ids") or []
        if not ids:
            return 0
        embeddings = source.get("embeddings")
        metadatas = source.get("metadatas") or []
        documents = source.get("documents") or []
        written = 0
        for start in range(0, len(ids), batch_size):
            end = start + batch_size
            with self._lock:
                target.upsert(
                    ids=ids[start:end],
                    embeddings=[list(v) for v in embeddings[start:end]],
                    metadatas=metadatas[start:end],
                    documents=documents[start:end],
                )
            written += len(ids[start:end])
        logger.info(
            "Migrated %d vector(s) for collection %s into partition %s.",
            written, collection_id, partition_name(collection_id, embedding_version),
        )
        return written


_vector_store: Optional[ChromaVectorStore] = None


def get_vector_store() -> ChromaVectorStore:
    global _vector_store
    if _vector_store is None:
        from app.core.config import get_settings

        settings = get_settings()
        _vector_store = ChromaVectorStore(
            settings.chroma_db_dir,
            hnsw_metadata(settings),
            partitioned=getattr(settings, "vector_index_partitioned", False),
            default_embedding_version=settings.embedding_version,
        )
    return _vector_store
