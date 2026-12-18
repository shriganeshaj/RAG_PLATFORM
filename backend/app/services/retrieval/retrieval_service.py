"""
Retrieval orchestration.

The pipeline, in the order it actually executes:

    authorization scope (already resolved by the caller)
      -> metadata pre-filter (tenant / collection / allowed documents)
      -> document-level routing            (optional)
      -> BM25  ┐
               ├ in parallel, each under its own timeout
      -> ANN   ┘
      -> Reciprocal Rank Fusion (or weighted fusion / single source)
      -> modality preference boost
      -> graph / entity / neighbour expansion
      -> deduplication + diversity selection
      -> hydration

Everything vector-DB-specific stays in db/vector_store.py and everything BM25
stays in db/metadata_store.py; this service only orchestrates, fuses, and
reports. The stages it added over the original dense/sparse/fuse core are all
individually switchable, because a stage that cannot be turned off cannot be
measured against its own absence.

Two properties this module is responsible for and worth stating plainly:

  Authorization is a PRE-filter. When an `AccessScope` restricts the caller to
  a subset of documents, that subset is pushed into both stores before they
  search. Nothing is retrieved and then hidden.

  A failing source degrades the answer, not the request. Each source runs under
  `retrieval_timeout_ms`; if one times out or raises, retrieval continues with
  whatever the other returned and records the fallback in `RetrievalResult.
  fallbacks` so a trace shows a hybrid query that silently became dense-only.
"""
from __future__ import annotations

import time
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Any, Optional

from app.core import cache_service as cs
from app.core.config import get_settings
from app.core.llm_client import embed_text
from app.core.llm_governor import deadline_scope
from app.core.logger import get_logger
from app.db.metadata_normalization import normalize_id
from app.db.metadata_store import MetadataStore
from app.db.vector_store import VectorStore
from app.models.schemas import NodeType, RetrievalStrategy, RetrievedChunk
from app.services.retrieval.diversity import DiversitySelector
from app.services.retrieval.document_resolver import DocumentResolver
from app.services.retrieval.document_router import DocumentRouter, RoutingDecision
from app.services.retrieval.entity_expansion import EntityExpander
from app.services.retrieval.graph_expansion import GraphExpander
from app.services.retrieval.neighbor_expansion import NeighborExpander
from app.services.retrieval.query_terms import build_or_query, build_phrase_query, extract_phrases
from app.services.retrieval import retrieval_redis_cache as rrc
from app.services.retrieval.query_understanding import QueryIntent, understand
from app.services.retrieval.retrieval_cache import (
    collection_tag, document_tag, get_caches, retrieval_cache_key,
)

logger = get_logger(__name__)

#: Shared worker pool for the parallel dense/sparse fan-out.
#:
#: Module-level rather than one pool per call, for a reason specific to
#: timeouts: a `with ThreadPoolExecutor(...)` block shuts the pool down on exit
#: and waits for its threads, so a source that HUNG would block the request
#: handler at exactly the moment the timeout was supposed to protect it. A
#: long-lived pool lets an abandoned future finish on its own time while the
#: request returns immediately.
_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="retrieval")


class _CachedFuture(Future):
    """A future that is already resolved because its stage was served from the cache (so `_collect_stage` knows not
    to write it back)."""


@dataclass
class RetrievalResult:
    """Everything one retrieval produced — the nodes plus how they got there.

    The extra fields exist so the trace can explain a ranking: which modality
    the query was read as wanting, which nodes were inferred from the graph
    rather than matched, where the time went, and whether any source failed.
    """
    chunks: list[RetrievedChunk] = field(default_factory=list)
    intent: Optional[QueryIntent] = None
    expansion: list[dict] = field(default_factory=list)
    modality_filter: Optional[list[NodeType]] = None
    # Per-stage wall-clock in milliseconds. Populated for whichever stages ran,
    # so an absent key means "did not run" rather than "took no time".
    timings: dict[str, float] = field(default_factory=dict)
    # Candidate counts at each stage — a latency number without the candidate
    # count that produced it is not reproducible.
    stats: dict[str, Any] = field(default_factory=dict)
    # Degradations that occurred, e.g. "bm25_timeout". Empty on a clean run.
    fallbacks: list[str] = field(default_factory=list)
    routing: Optional[RoutingDecision] = None
    cache_hit: bool = False

    def telemetry(self) -> dict:
        """Flat, non-textual summary for a trace span."""
        data = {
            "timings_ms": {k: round(v, 2) for k, v in self.timings.items()},
            "counts": dict(self.stats),
            "fallbacks": list(self.fallbacks),
            "cache_hit": self.cache_hit,
        }
        if self.routing is not None:
            data["routing"] = self.routing.telemetry()
        return data


def run_retrieval(retrieval, **kwargs) -> RetrievalResult:
    """Call a retriever and always get a `RetrievalResult` back.

    `RetrievalService` is injected through FastAPI's dependency system and is
    genuinely substitutable, so callers must not assume the richer multimodal
    interface is present. Anything implementing only the base `retrieve()`
    contract still works — it simply reports no intent and no expansion.
    """
    if hasattr(retrieval, "retrieve_multimodal"):
        return retrieval.retrieve_multimodal(**kwargs)

    base = {
        k: v for k, v in kwargs.items()
        if k not in ("modalities", "expand_graph", "expand_entities", "access")
    }
    return RetrievalResult(chunks=retrieval.retrieve(**base))


class RetrievalService:
    def __init__(
        self,
        vector_store: VectorStore,
        metadata_store: MetadataStore,
        settings=None,
    ):
        self.vector_store = vector_store
        self.metadata_store = metadata_store
        self.settings = settings or get_settings()
        self.expander = GraphExpander(metadata_store, self.settings)
        self.entity_expander = EntityExpander(metadata_store, self.settings)
        self.neighbor_expander = NeighborExpander(metadata_store, self.settings)
        self.diversity = DiversitySelector(self.settings)
        self.router = DocumentRouter(metadata_store, self.settings)
        # Resolves "the 2024 pricing sheet" / other versions of a document from
        # metadata alone; consulted by planned_retrieval, not by this class.
        self.resolver = DocumentResolver(metadata_store, self.settings)

    # -- Public API --------------------------------------------------------

    def retrieve(
        self,
        query: str,
        collection_id: str,
        top_k: int,
        document_id: Optional[str] = None,
        strategy: Optional[RetrievalStrategy] = None,
        modalities: Optional[list[NodeType]] = None,
        expand_graph: Optional[bool] = None,
        expand_entities: Optional[bool] = None,
        access=None,
    ) -> list[RetrievedChunk]:
        """Backward-compatible entry point: returns just the nodes."""
        return self.retrieve_multimodal(
            query, collection_id, top_k, document_id, strategy, modalities,
            expand_graph, expand_entities, access,
        ).chunks

    def retrieve_multimodal(
        self,
        query: str,
        collection_id: str,
        top_k: int,
        document_id: Optional[str] = None,
        strategy: Optional[RetrievalStrategy] = None,
        modalities: Optional[list[NodeType]] = None,
        expand_graph: Optional[bool] = None,
        expand_entities: Optional[bool] = None,
        access=None,
    ) -> RetrievalResult:
        """Search every modality, fuse, apply modality preference, expand along
        the relationship graph, then deduplicate.

        `modalities`, when given, is a HARD filter pushed down into both the
        vector and keyword stores — it is an explicit caller instruction. When
        it is absent, query understanding infers a *preference* instead, which
        is applied as a post-fusion boost so nothing is excluded outright.

        `access` is an `app.auth.authorization.AccessScope`. When it restricts
        the caller to a subset of documents, that subset becomes a hard
        pre-filter on both sources. Passing None means "no restriction", which
        is what every pre-tenancy caller and every test gets.
        """
        strategy = strategy or RetrievalStrategy(self.settings.retrieval_strategy)
        if not getattr(self.settings, "enable_hybrid", True) and strategy in (
            RetrievalStrategy.HYBRID_RRF, RetrievalStrategy.HYBRID_WEIGHTED
        ):
            strategy = RetrievalStrategy.DENSE
        intent = understand(query) if not modalities else None
        allowed_document_ids = getattr(access, "allowed_document_ids", None)
        core = dict(
            query=query, collection_id=collection_id, top_k=top_k, document_id=document_id, strategy=strategy,
            modalities=modalities, expand_graph=expand_graph, expand_entities=expand_entities, access=access,
            intent=intent,
        )

        if cs.configured() and getattr(self.settings, "cache_enabled", False):
            # The Redis tier (shared by every worker, versioned by durable epochs). While Redis is configured the
            # process-local cache below is OFF even if Redis is momentarily down: its invalidation reaches only the
            # process that ran it, so behind several workers it is not safe to fall back to. A request that cannot
            # use the tier simply runs uncached.
            ctx = rrc.build_context(
                self, query, collection_id, top_k, strategy, document_id, modalities, allowed_document_ids,
                access, expand_graph, expand_entities,
            )
            if ctx is not None and cs.category_enabled(cs.RETRIEVAL_FINAL):
                return self._retrieve_via_redis(ctx, core, intent, modalities)
            return self._retrieve_core(**core, rctx=ctx)

        cache_key = self._cache_key(
            query, collection_id, top_k, strategy, document_id, modalities,
            allowed_document_ids, access,
        )
        if cache_key:
            cached = get_caches().retrieval.get(cache_key)
            if cached is not None:
                logger.debug("Retrieval cache hit for collection %s.", collection_id)
                return self._from_cache(cached, intent, modalities)
        result = self._retrieve_core(**core)
        # A degraded result is never cached: a bm25 timeout would otherwise pin a dense-only answer in place for
        # the whole TTL.
        if cache_key and not result.fallbacks:
            # Tagged with the collection and every document it drew from, so a delete or re-ingest can evict
            # exactly the entries it makes wrong. A COPY is stored: downstream stages (the reranker overwrites
            # `score`) mutate the chunks of the object they are handed, which would otherwise rewrite the cache entry.
            tags = {collection_tag(collection_id)} | {document_tag(c.document_id) for c in result.chunks}
            get_caches().retrieval.put(cache_key, self._from_cache(result, intent, modalities), tags=tags)
        return result

    # -- Redis tier ----------------------------------------------------------

    def _retrieve_via_redis(self, ctx, core: dict, intent, modalities) -> RetrievalResult:
        started = time.perf_counter()
        result, source = cs.get_cache().get_or_compute(
            cs.RETRIEVAL_FINAL, ctx.final_key,
            lambda: self._retrieve_core(**core, rctx=ctx),
            encode=self._final_encode,
            decode=lambda data, meta: self._final_decode(data, meta, ctx, intent, modalities, started),
            cacheable=lambda r: not r.fallbacks,       # never store a degraded (timed-out / failed-source) result
        )
        # hit | collapsed (shared with a concurrent identical request) | peer (computed by another worker) | miss | bypass
        result.stats["cache_final"] = source
        return result

    @staticmethod
    def _final_encode(result: RetrievalResult) -> tuple[dict, dict]:
        """The ranking and its bookkeeping, JSON-clean. Text and document content are deliberately absent."""
        import json

        routing = result.routing
        data = {
            "chunks": rrc.encode_chunks(result.chunks),
            "expansion": json.loads(json.dumps(result.expansion, default=str)),
            "stats": json.loads(json.dumps(result.stats, default=str)),
            "timings": {k: round(float(v), 3) for k, v in result.timings.items()},
            "routing": None if routing is None else {
                "engaged": routing.engaged, "document_ids": sorted(routing.document_ids),
                "scores": dict(routing.scores), "candidate_documents": routing.candidate_documents,
                "reason": routing.reason,
            },
        }
        return data, {}

    def _final_decode(self, data, meta, ctx, intent, modalities, started) -> Optional[RetrievalResult]:
        """Rebuild a cached ranking into a RetrievalResult, or None if it no longer fits (see rebuild_chunks)."""
        if not isinstance(data, dict):
            return None
        chunks = rrc.rebuild_chunks(
            ctx.store, data.get("chunks"), collection_id=ctx.collection_id, document_id=ctx.document_id,
            allowed=ctx.allowed,
        )
        if chunks is None:
            return None
        self._attach_document_names(chunks)
        token = rrc.scope_token(ctx.tenant_id, ctx.allowed)
        for chunk in chunks:
            chunk.cache_scope = token
        routing = None
        if isinstance(data.get("routing"), dict):
            r = data["routing"]
            routing = RoutingDecision(
                engaged=bool(r.get("engaged")), document_ids=frozenset(r.get("document_ids") or ()),
                scores=dict(r.get("scores") or {}), candidate_documents=int(r.get("candidate_documents") or 0),
                reason=str(r.get("reason") or ""),
            )
        spent = (time.perf_counter() - started) * 1000.0
        stats = dict(data.get("stats") or {})
        stats.update(cache_final="hit", computed_timings_ms=data.get("timings") or {})
        return RetrievalResult(
            chunks=chunks, intent=intent, expansion=list(data.get("expansion") or []), modality_filter=modalities,
            # What THIS request spent. The timings of the computation that produced the entry are kept apart in
            # stats["computed_timings_ms"], so a hit is never reported as having run BM25 or an ANN search.
            timings={"cache_lookup": spent, "retrieval_total": spent},
            stats=stats, fallbacks=[], routing=routing, cache_hit=True,
        )

    def _retrieve_core(
        self, *, query: str, collection_id: str, top_k: int, document_id: Optional[str], strategy,
        modalities, expand_graph, expand_entities, access, intent, rctx=None,
    ) -> RetrievalResult:
        """The retrieval pipeline itself. It does not cache its own result (the caller decides that); `rctx`, when
        present, enables the per-stage Redis caches for the dense, sparse and exact searches."""
        timings: dict[str, float] = {}
        stats: dict[str, Any] = {}
        fallbacks: list[str] = []
        allowed_document_ids = getattr(access, "allowed_document_ids", None)

        # Hybrid strategies over-fetch a candidate pool from each source so the
        # fusion has more than top_k items to rank; single-source strategies
        # only need top_k.
        hybrid = strategy in (RetrievalStrategy.HYBRID_RRF, RetrievalStrategy.HYBRID_WEIGHTED)
        vector_k = max(top_k, self._budget("resolved_vector_top_k")) if hybrid else top_k
        bm25_k = max(top_k, self._budget("resolved_bm25_top_k")) if hybrid else top_k

        # --- Document-level routing --------------------------------------
        routing = RoutingDecision(reason="disabled")
        query_embedding: Optional[list[float]] = None
        if self.router.enabled and strategy != RetrievalStrategy.SPARSE:
            started = time.perf_counter()
            query_embedding = self._embed(query, timings)
            routing = self.router.route(query_embedding, collection_id, allowed_document_ids)
            timings["document_routing"] = (time.perf_counter() - started) * 1000.0
        if routing.engaged:
            # Over-fetch on the dense side so enforcing the routed set on the
            # results still leaves a full pool — see document_router.py for why
            # the restriction is not pushed into the vector query itself.
            vector_k = int(vector_k * self.router.overfetch_factor())

        route_ids = routing.document_ids if routing.engaged else None

        # --- Exact identifiers --------------------------------------------
        # Identifier-shaped words ("ERR_KQ_4031", "POL-RF-2024-03") and quoted
        # spans become phrase queries on the keyword index, searched alongside
        # the other two sources and fused with extra weight. See query_terms.py.
        exact_future: Optional[Future] = None
        if (
            strategy != RetrievalStrategy.DENSE
            and getattr(self.settings, "exact_match_enabled", False)
        ):
            phrase_query = build_phrase_query(extract_phrases(query))
            if phrase_query:
                exact_params = ("exact", bm25_k, self._route_digest(route_ids))
                exact_started = time.perf_counter()
                exact_future = self._submit_stage(
                    rctx, cs.RETRIEVAL_EXACT, exact_params, self._sparse_scope(allowed_document_ids, route_ids),
                    timings, "exact_search", self._sparse, query, collection_id, bm25_k, document_id, modalities,
                    allowed_document_ids, route_ids, timings, phrase_query, "exact_search",
                )

        # --- Search -------------------------------------------------------
        if strategy == RetrievalStrategy.DENSE:
            dense = self._inline_stage(
                rctx, cs.RETRIEVAL_DENSE, ("dense", vector_k), None, timings, "vector_search",
                lambda: self._dense(
                    query, collection_id, vector_k, document_id, modalities,
                    allowed_document_ids, query_embedding, timings,
                ),
            )
            sparse = []
        elif strategy == RetrievalStrategy.SPARSE:
            dense = []
            sparse = self._inline_stage(
                rctx, cs.RETRIEVAL_SPARSE, ("sparse", bm25_k, self._route_digest(route_ids)),
                self._sparse_scope(allowed_document_ids, route_ids), timings, "bm25_search",
                lambda: self._sparse(
                    query, collection_id, bm25_k, document_id, modalities,
                    allowed_document_ids, route_ids, timings,
                ),
            )
        else:
            dense, sparse = self._dense_and_sparse(
                query, collection_id, vector_k, bm25_k, document_id, modalities,
                allowed_document_ids, route_ids, query_embedding, timings, fallbacks, rctx,
            )

        exact: list[RetrievedChunk] = []
        if exact_future is not None:
            exact = self._collect_stage(
                exact_future, self._timeout_seconds("retrieval_timeout_ms"), "exact", fallbacks,
                rctx, cs.RETRIEVAL_EXACT, exact_params, exact_started,
            )
            for chunk in exact:
                chunk.retrieved_via = "exact"

        stats["vector_count"] = len(dense)
        stats["bm25_count"] = len(sparse)
        if exact_future is not None:
            stats["exact_count"] = len(exact)

        if route_ids is not None and dense:
            before = len(dense)
            dense = [c for c in dense if c.document_id in route_ids]
            stats["routing_filtered_out"] = before - len(dense)

        # --- Fusion -------------------------------------------------------
        started = time.perf_counter()
        if strategy == RetrievalStrategy.DENSE:
            results = dense
        elif strategy == RetrievalStrategy.SPARSE:
            results = self._rrf_fuse([], sparse, exact) if exact else sparse
        elif strategy == RetrievalStrategy.HYBRID_WEIGHTED:
            # Weighted fusion normalises scores, which an exact-match list does
            # not have a comparable scale for; its hits simply lead the sparse
            # list.
            seen = {c.chunk_id for c in exact}
            results = self._weighted_fuse(dense, exact + [c for c in sparse if c.chunk_id not in seen])
        else:  # HYBRID_RRF (default)
            results = self._rrf_fuse(dense, sparse, exact)
        timings["fusion"] = (time.perf_counter() - started) * 1000.0
        stats["fused_count"] = len(results)

        if intent is not None and intent.has_preference:
            # Dense-only results still carry raw Chroma distances (lower = better);
            # every fused list is similarity-like (higher = better).
            results = self._apply_modality_boost(
                results, intent, lower_is_better=strategy == RetrievalStrategy.DENSE,
            )

        final = results[: self._budget("resolved_hybrid_top_k", floor=top_k)]

        # --- Expansion ----------------------------------------------------
        expansion: list[dict] = []
        started = time.perf_counter()
        # `getattr` defaults (the convention already used for rerank_min_score):
        # settings may be a partial object injected by a caller or a test, and
        # a settings object that does not know about multimodal cannot be
        # asking for graph expansion — so absence means off.
        should_expand = (
            expand_graph
            if expand_graph is not None
            else (
                getattr(self.settings, "multimodal_enabled", False)
                and getattr(self.settings, "graph_expansion_enabled", False)
            )
        )
        if should_expand:
            final, graph_records = self.expander.expand(final, allowed_types=modalities)
            expansion.extend(graph_records)

        # Same absence-means-off convention as graph expansion above: a
        # settings object that doesn't know about the entity graph can't be
        # asking to expand through it.
        should_expand_entities = (
            expand_entities
            if expand_entities is not None
            else getattr(self.settings, "entity_expansion_enabled", False)
        )
        if should_expand_entities:
            final, entity_records = self.entity_expander.expand(
                final, allowed_document_ids=allowed_document_ids,
            )
            expansion.extend(entity_records)

        if getattr(self.settings, "parent_expansion_enabled", False):
            final, neighbor_records = self.neighbor_expander.expand(final, allowed_types=modalities)
            expansion.extend(neighbor_records)
        # Expansion walks edges and entity mentions, which do not know about
        # authorization: an entity named in a permitted document is also named in
        # a restricted one, and the walk would happily pull that passage in. The
        # seeds were scoped; what they pulled in must be too.
        final, escaped = self._confine_to_scope(final, collection_id, allowed_document_ids)
        if escaped:
            stats["scope_dropped"] = escaped
        if expansion:
            timings["expansion"] = (time.perf_counter() - started) * 1000.0
        stats["expanded_count"] = len(expansion)

        # --- Deduplication + diversity ------------------------------------
        if getattr(self.settings, "dedup_enabled", False):
            started = time.perf_counter()
            final, diversity_stats = self.diversity.select(final, limit=top_k)
            timings["dedup_diversity"] = (time.perf_counter() - started) * 1000.0
            stats["diversity"] = diversity_stats.as_dict()
        else:
            final = self._trim_with_attachments(final, top_k)

        # --- Hydrate ------------------------------------------------------
        # Dense hits carry only the light metadata Chroma stores, and sparse
        # hits only what FTS holds. Filling both from the node store here means
        # downstream code never has to care which source found a node.
        started = time.perf_counter()
        final = self._hydrate(final)
        self._attach_document_names(final)
        timings["hydrate"] = (time.perf_counter() - started) * 1000.0
        stats["final_count"] = len(final)
        timings["retrieval_total"] = sum(
            v for k, v in timings.items() if k != "retrieval_total"
        )

        logger.info(
            "Retrieval[%s] collection=%s doc=%s -> %d results (top_k=%d, +%d expanded, %.0fms)",
            strategy.value, collection_id, document_id or "*",
            len(final), top_k, len(expansion), timings["retrieval_total"],
        )
        scope_token = rrc.scope_token(getattr(access, "tenant_id", None), allowed_document_ids)
        for chunk in final:
            chunk.cache_scope = scope_token
        return RetrievalResult(
            chunks=final, intent=intent, expansion=expansion, modality_filter=modalities,
            timings=timings, stats=stats, fallbacks=fallbacks, routing=routing,
        )

    # -- Budgets -----------------------------------------------------------

    def _budget(self, name: str, floor: int = 0) -> int:
        """Read a resolved per-stage budget, tolerating a partial settings
        object (tests and callers inject SimpleNamespace settings that predate
        these properties). Falls back to retrieval_candidate_k, which is what
        those callers already configured."""
        value = getattr(self.settings, name, None)
        if not value:
            value = getattr(self.settings, "retrieval_candidate_k", 20)
        return max(floor, int(value))

    def _cache_key(
        self, query, collection_id, top_k, strategy, document_id, modalities,
        allowed_document_ids, access,
    ) -> Optional[str]:
        if not getattr(self.settings, "cache_enabled", False):
            return None
        version = getattr(self.settings, "retrieval_version", None)
        if not version:
            # Without a version identifier a cache entry cannot be invalidated
            # by a settings change, so caching would be unsafe. Skip it rather
            # than key on something weaker.
            return None
        return retrieval_cache_key(
            tenant_id=getattr(access, "tenant_id", "default"),
            collection_id=collection_id,
            query=query,
            version=version,
            top_k=top_k,
            strategy=strategy.value,
            document_id=document_id,
            modalities=modalities,
            allowed_document_ids=allowed_document_ids,
        )

    @staticmethod
    def _from_cache(cached: RetrievalResult, intent, modalities) -> RetrievalResult:
        """Return a cached result as a fresh object.

        The chunks are deep-copied because downstream stages mutate them in
        place (reranking overwrites `score`, hydration fills fields), and a
        cached object handed out twice would accumulate the first caller's
        edits.
        """
        return RetrievalResult(
            chunks=[c.model_copy(deep=True) for c in cached.chunks],
            intent=intent,
            expansion=list(cached.expansion),
            modality_filter=modalities,
            timings=dict(cached.timings),
            stats=dict(cached.stats),
            fallbacks=list(cached.fallbacks),
            routing=cached.routing,
            cache_hit=True,
        )

    @staticmethod
    def _trim_with_attachments(chunks: list[RetrievedChunk], top_k: int) -> list[RetrievedChunk]:
        """Trim ranked hits to top_k while keeping attached context whose
        parent survived — the pre-dedup behaviour, preserved for deployments
        that turn diversity off."""
        ranked = [c for c in chunks if c.retrieved_via not in ("graph", "entity", "neighbor")]
        attached = [c for c in chunks if c.retrieved_via in ("graph", "entity", "neighbor")]
        kept = ranked[:top_k]
        surviving = {c.chunk_id for c in kept}
        return kept + [
            c for c in attached if not c.graph_parent_id or c.graph_parent_id in surviving
        ]

    # -- Parallel retrieval --------------------------------------------------

    def _dense_and_sparse(
        self, query: str, collection_id: str, vector_k: int, bm25_k: int,
        document_id: Optional[str], modalities: Optional[list[NodeType]],
        allowed_document_ids, route_ids, query_embedding, timings: dict,
        fallbacks: list[str], rctx=None,
    ) -> tuple[list[RetrievedChunk], list[RetrievedChunk]]:
        """Run dense (vector) and sparse (BM25) search CONCURRENTLY, each under
        its own timeout.

        The two searches share no dependency — dense needs a query embedding,
        sparse needs raw query tokens — so running them sequentially only ever
        costs wall-clock for no reason.

        Threads, not asyncio: both `vector_store.search` and
        `metadata_store.search_fts` are synchronous (Chroma's client and
        sqlite3 are both blocking), so a thread pool is what actually overlaps
        their I/O — converting the request handler to an async def would not,
        since these calls have no awaitable form.

        A source that times out or raises yields an empty list and a recorded
        fallback. Hybrid retrieval then continues with the other source, which
        is a materially worse answer but still an answer — the alternative is
        failing a request because one index was slow.
        """
        timeout = self._timeout_seconds("retrieval_timeout_ms")
        # BM25 starts first and overlaps the embedding call below. (With the Redis tier a cached BM25 ranking is
        # already resolved here and nothing is submitted.)
        sparse_params = ("sparse", bm25_k, self._route_digest(route_ids))
        sparse_started = time.perf_counter()
        sparse_future: Future = self._submit_stage(
            rctx, cs.RETRIEVAL_SPARSE, sparse_params, self._sparse_scope(allowed_document_ids, route_ids),
            timings, "bm25_search", self._sparse, query, collection_id, bm25_k, document_id, modalities,
            allowed_document_ids, route_ids, timings,
        )
        # A cached dense ranking means no query embedding and no ANN search at all.
        dense_params = ("dense", vector_k)
        dense_started = time.perf_counter()
        cached_dense = self._stage_lookup(rctx, cs.RETRIEVAL_DENSE, dense_params, None, timings, "vector_search")
        dense: list[RetrievedChunk] = cached_dense if cached_dense is not None else []
        # The query embedding is a remote call with its OWN budget. It used to share the
        # vector timeout, so a 2 s embedding left the index search 3 s of a 5 s limit -- and a
        # cold filtered search (4.5 s measured) was then abandoned, silently turning "hybrid"
        # retrieval into BM25-only (observed: vector_count 0, fallback vector_timeout).
        if cached_dense is None and query_embedding is None:
            embed_future: Future = _POOL.submit(self._embed, query, timings)
            try:
                query_embedding = embed_future.result(
                    timeout=self._timeout_seconds("embedding_timeout_ms")
                )
            except FutureTimeout:
                fallbacks.append("embedding_timeout")
                logger.warning("Query embedding exceeded its budget; continuing without dense search.")
            except Exception:  # noqa: BLE001
                fallbacks.append("embedding_error")
                logger.exception("Query embedding failed; continuing without dense search.")
        if cached_dense is None and query_embedding is not None:
            # From here the clock is the index search alone.
            dense_future: Future = _POOL.submit(
                self._dense, query, collection_id, vector_k, document_id, modalities,
                allowed_document_ids, query_embedding, timings,
            )
            before = len(fallbacks)
            dense = self._await(dense_future, self._timeout_seconds("vector_search_timeout_ms") or timeout,
                                "vector", fallbacks)
            if len(fallbacks) == before:       # stored by the awaiting thread, and only for a source that answered
                self._stage_store(
                    rctx, cs.RETRIEVAL_DENSE, dense_params, dense, (time.perf_counter() - dense_started) * 1000.0,
                )
        sparse = self._collect_stage(
            sparse_future, timeout, "bm25", fallbacks, rctx, cs.RETRIEVAL_SPARSE, sparse_params, sparse_started,
        )
        return dense, sparse

    # -- Redis stage caches ---------------------------------------------------

    @staticmethod
    def _route_digest(route_ids) -> str:
        return "-" if route_ids is None else cs.stable_hash("route", *sorted(route_ids))

    def _stage_lookup(self, rctx, category: str, params: tuple, scope, timings: dict, timing_key: str):
        """A cached stage ranking rebuilt from the current node store (and re-confined to the caller's scope), or None.
        The time this request spent on it is recorded under the stage's own timing key."""
        if rctx is None or not cs.category_enabled(category):
            return None
        started = time.perf_counter()
        hit = cs.get_cache().lookup(
            category, rctx.stage_key(category, *params),
            lambda data, _meta: rrc.rebuild_chunks(
                rctx.store, data, collection_id=rctx.collection_id, document_id=rctx.document_id,
                allowed=rctx.allowed, scope=scope,
            ),
        )
        if hit is not None:
            timings[timing_key] = (time.perf_counter() - started) * 1000.0
        return hit

    def _stage_store(self, rctx, category: str, params: tuple, chunks: list[RetrievedChunk], took_ms: float) -> None:
        if rctx is None or not cs.category_enabled(category):
            return
        cs.get_cache().store(
            category, rctx.stage_key(category, *params), rrc.encode_chunks(chunks), {"ms": round(took_ms, 2)},
        )

    def _submit_stage(self, rctx, category, params, scope, timings, timing_key, fn, *args) -> Future:
        """Submit a search to the pool -- or, when its ranking is cached, hand back an already-resolved future."""
        cached = self._stage_lookup(rctx, category, params, scope, timings, timing_key)
        if cached is not None:
            future = _CachedFuture()
            future.set_result(cached)
            return future
        return _POOL.submit(fn, *args)

    def _inline_stage(self, rctx, category, params, scope, timings, timing_key, compute):
        """Single-source strategies run their search on the request thread: look up, else compute and store."""
        cached = self._stage_lookup(rctx, category, params, scope, timings, timing_key)
        if cached is not None:
            return cached
        started = time.perf_counter()
        result = compute()
        self._stage_store(rctx, category, params, result, (time.perf_counter() - started) * 1000.0)
        return result

    def _collect_stage(self, future, timeout, label, fallbacks, rctx, category, params, started) -> list[RetrievedChunk]:
        """`_await`, then store the ranking -- from THIS thread, and only when the source answered in time. A worker
        thread that finishes after the request has given up never writes: its result describes a request that has
        already been served without it."""
        before = len(fallbacks)
        result = self._await(future, timeout, label, fallbacks)
        if rctx is not None and not isinstance(future, _CachedFuture) and len(fallbacks) == before:
            self._stage_store(rctx, category, params, result, (time.perf_counter() - started) * 1000.0)
        return result

    def _timeout_seconds(self, setting: str) -> Optional[float]:
        milliseconds = getattr(self.settings, setting, 0) or 0
        return (milliseconds / 1000.0) if milliseconds > 0 else None

    @staticmethod
    def _await(
        future: Future, timeout: Optional[float], label: str, fallbacks: list[str],
    ) -> list[RetrievedChunk]:
        try:
            return future.result(timeout=timeout)
        except FutureTimeout:
            fallbacks.append(f"{label}_timeout")
            logger.warning(
                "%s retrieval exceeded %.1fs; continuing without it.", label, timeout or 0.0
            )
        except Exception:  # noqa: BLE001 — one dead source must not fail the request
            fallbacks.append(f"{label}_error")
            logger.exception("%s retrieval failed; continuing without it.", label)
        return []

    # -- Single-source retrievers -----------------------------------------

    def _embed(self, query: str, timings: dict) -> list[float]:
        """Embed the query once per request, even when both routing and dense
        search need it. `embed_text` is itself LRU-cached, but the timing
        recorded here must reflect the real first call, not a cache hit."""
        started = time.perf_counter()
        # The embedding budget is a real deadline on this call (queue wait, retries and the HTTP read
        # timeout all end with it), not just the time the caller is willing to wait: otherwise a call the
        # request abandoned at `embedding_timeout_ms` went on retrying in its worker thread.
        budget = self._timeout_seconds("embedding_timeout_ms")
        with deadline_scope(budget):
            embedding = embed_text(query)
        timings.setdefault("query_embedding", (time.perf_counter() - started) * 1000.0)
        return embedding

    def _dense(
        self, query: str, collection_id: str, top_k: int, document_id: Optional[str],
        modalities: Optional[list[NodeType]] = None, allowed_document_ids=None,
        query_embedding: Optional[list[float]] = None, timings: Optional[dict] = None,
    ) -> list[RetrievedChunk]:
        timings = timings if timings is not None else {}
        query_embedding = query_embedding or self._embed(query, timings)
        kwargs = dict(
            query_embedding=query_embedding,
            top_k=top_k,
            collection_id=collection_id,
            document_id=document_id,
            embedding_version=getattr(self.settings, "embedding_version", None),
        )
        # Only sent when a hard modality filter was actually requested, so a
        # VectorStore implementation predating multimodal support still
        # satisfies the Protocol for every ordinary query.
        if modalities:
            kwargs["node_types"] = modalities
        prefiltered = False
        if allowed_document_ids is not None:
            prefiltered = self._dense_scope(kwargs, collection_id, allowed_document_ids)
        started = time.perf_counter()
        try:
            results = self.vector_store.search(**kwargs)
        except TypeError:
            # A substituted store may not accept the document pre-filter; the
            # backstop below still enforces the scope on what it returns.
            if "document_ids" not in kwargs:
                raise
            kwargs.pop("document_ids")
            prefiltered = False
            results = self.vector_store.search(**kwargs)
        timings["vector_search"] = (time.perf_counter() - started) * 1000.0
        results = self._enforce_document_scope(results, allowed_document_ids, "dense")
        logger.debug("Dense search returned %d chunks (document pre-filter: %s)", len(results), prefiltered)
        return results

    def _dense_scope(self, kwargs: dict, collection_id: str, allowed_document_ids) -> bool:
        """Decide how a restricted caller's dense search honours its document set.

        The vector side cannot take a document set for free: a Chroma `where`
        filter costs O(matched vectors) (see the partitioning notes in
        db/vector_store.py), so pushing the allow-list down for a whole
        collection would reintroduce exactly that cost. Ignoring it and
        discarding afterwards is the opposite failure: ANN returns the global
        top-k, and when the caller may read only a few documents of a large
        collection, nearly all of that top-k belongs to documents they may not
        read. The backstop then correctly throws it away and leaves the dense
        side empty -- a silent recall loss that only restricted users ever see.

        So: when the permitted documents hold few vectors, filter in the index
        (cheap because the matched set is small, and exact). Otherwise search
        unfiltered but fetch proportionally more, so the permitted share of the
        global top-k still fills the pool. Returns True when the filter was
        pushed down.
        """
        limit = int(getattr(self.settings, "dense_prefilter_max_chunks", 0) or 0)
        if limit <= 0 or not hasattr(self.metadata_store, "count_chunks"):
            return False
        try:
            permitted = self.metadata_store.count_chunks(collection_id, sorted(allowed_document_ids))
            if permitted <= limit:
                kwargs["document_ids"] = sorted(allowed_document_ids)
                return True
            total = self.metadata_store.count_chunks(collection_id)
        except Exception:  # noqa: BLE001 -- sizing is an optimisation; the backstop still holds
            logger.debug("Could not size the dense document scope; using the backstop only.", exc_info=True)
            return False
        if permitted and total > permitted:
            factor = min(6, -(-total // permitted))  # ceil, bounded
            kwargs["top_k"] = int(kwargs["top_k"]) * factor
        return False

    def _sparse(
        self, query: str, collection_id: str, top_k: int, document_id: Optional[str],
        modalities: Optional[list[NodeType]] = None, allowed_document_ids=None,
        route_ids=None, timings: Optional[dict] = None, match: Optional[str] = None,
        timing_key: str = "bm25_search",
    ) -> list[RetrievedChunk]:
        timings = timings if timings is not None else {}
        kwargs = dict(
            query=query,
            collection_id=collection_id,
            document_id=document_id,
            top_k=top_k,
        )
        if match is None and getattr(self.settings, "keyword_query_cleaning", False):
            # Function words out; an all-function-word question keeps its tokens.
            match = build_or_query(query) or None
        if match:
            kwargs["match"] = match
        if modalities:
            kwargs["node_types"] = modalities
        # A document-id restriction IS cheap on this side — `documents` and
        # `document_nodes` are indexed by it — so unlike the vector store, the
        # sparse search takes both the authorization scope and the routing
        # decision as real pre-filters rather than post-filters.
        scope = self._sparse_scope(allowed_document_ids, route_ids)
        if scope is not None:
            if not scope:
                return []
            kwargs["document_ids"] = sorted(scope)
        started = time.perf_counter()
        results = self._search_fts_degrading(kwargs)
        if scope is not None and "document_ids" not in kwargs:
            results = self._enforce_document_scope(results, scope, "sparse")
        timings[timing_key] = (time.perf_counter() - started) * 1000.0
        logger.debug("Sparse search returned %d chunks", len(results))
        return results

    def _search_fts_degrading(self, kwargs: dict) -> list[RetrievedChunk]:
        """Call `search_fts`, dropping optional keyword arguments one at a time
        for a substituted store that does not know them: the custom MATCH
        expression first (a precision refinement), the document pre-filter last
        (a scope the caller then enforces on the results). Mutates `kwargs` so
        the caller can see which survived."""
        for optional in (None, "match", "document_ids"):
            if optional:
                if optional not in kwargs:
                    continue
                kwargs.pop(optional)
            try:
                return self.metadata_store.search_fts(**kwargs)
            except TypeError:
                continue
        return self.metadata_store.search_fts(**kwargs)

    @staticmethod
    def _sparse_scope(allowed_document_ids, route_ids) -> Optional[set]:
        """Intersect the authorization scope with the routing decision.

        Authorization narrows what MAY be read; routing narrows what is WORTH
        reading. The intersection is correct for both, and the authorization
        half can never be widened by routing because intersection only shrinks.
        """
        if allowed_document_ids is None and route_ids is None:
            return None
        if allowed_document_ids is None:
            return set(route_ids)
        if route_ids is None:
            return set(allowed_document_ids)
        return set(allowed_document_ids) & set(route_ids)

    @staticmethod
    def _enforce_document_scope(
        results: list[RetrievedChunk], allowed_document_ids, source: str,
    ) -> list[RetrievedChunk]:
        """Last-line enforcement of an authorization scope.

        This is a BACKSTOP, not the mechanism: the scope is already a pre-filter
        on the sparse side, and the vector side is physically partitioned per
        collection. It exists because an authorization control with only one
        enforcement point is one refactor away from being no control at all,
        and because the dense path cannot push a document set into Chroma
        without reintroducing the O(matched set) filter this pipeline was
        redesigned to remove. Anything it actually drops is logged as a warning,
        since in a correct system it should drop nothing.
        """
        if allowed_document_ids is None:
            return results
        permitted = [c for c in results if c.document_id in allowed_document_ids]
        if len(permitted) != len(results):
            logger.warning(
                "Authorization backstop dropped %d unauthorized %s result(s).",
                len(results) - len(permitted), source,
            )
        return permitted

    @staticmethod
    def _confine_to_scope(
        results: list[RetrievedChunk], collection_id: str, allowed_document_ids,
    ) -> tuple[list[RetrievedChunk], int]:
        """Final gate: every chunk about to leave retrieval is in THIS
        collection and, if the caller is restricted, in a permitted document.

        The pre-filters make this a no-op for correct data; it exists for the
        paths that cannot pre-filter (graph / entity / neighbour expansion read
        by chunk id) and so that a bug in one of them is a dropped chunk, not a
        disclosed one. Returns (kept, number dropped). Dropped chunks are logged
        as warnings because in a correct system there are none.
        """
        wanted = normalize_id(collection_id)

        def in_collection(chunk: RetrievedChunk) -> bool:
            # Direct hits come from a per-collection vector partition / a
            # collection-filtered FTS query, so only chunks that were fetched by
            # id (the expanders) can carry a foreign collection.
            if chunk.retrieved_via not in ("graph", "entity", "neighbor"):
                return True
            return not chunk.collection_id or normalize_id(chunk.collection_id) == wanted

        kept = [
            c for c in results
            if in_collection(c)
            and (allowed_document_ids is None or c.document_id in allowed_document_ids)
        ]
        dropped = len(results) - len(kept)
        if dropped:
            logger.warning(
                "Authorization backstop dropped %d out-of-scope chunk(s) after expansion.", dropped,
            )
        return kept, dropped

    # -- Modality preference ------------------------------------------------

    def _apply_modality_boost(
        self, results: list[RetrievedChunk], intent: QueryIntent, lower_is_better: bool = False,
    ) -> list[RetrievedChunk]:
        """Lift the modalities the question asked for, without excluding others.

        Multiplicative so it is scale-free: RRF scores sit around 0.03 while
        weighted-fusion scores span 0-1, and one additive constant cannot serve
        both. `lower_is_better` is for raw distances (dense-only): the boost
        divides instead and the sort is ascending. Sorting distances descending
        used to put the WORST match first on every dense-only query with a
        modality preference.
        """
        boost = getattr(self.settings, "modality_boost", 0.0)
        if boost <= 0:
            return results
        preferred = set(intent.preferred_modalities)
        factor = 1.0 / (1.0 + boost) if lower_is_better else 1.0 + boost
        for chunk in results:
            if chunk.node_type in preferred:
                chunk.score = round(chunk.score * factor, 6)
        boosted = sorted(results, key=lambda c: c.score, reverse=not lower_is_better)
        logger.debug(
            "Modality boost x%.2f applied to %s (%s)",
            1.0 + boost, [m.value for m in preferred], intent.reason,
        )
        return boosted

    # -- Hydration ----------------------------------------------------------

    def _attach_document_names(self, results: list[RetrievedChunk]) -> None:
        """Stamp each chunk with its document's filename (one batched lookup), so
        the prompt and the citation list can say which document -- and so which
        version -- a passage belongs to. Best effort: a store without the lookup,
        or a failed one, leaves names empty and changes nothing else."""
        if not results or not hasattr(self.metadata_store, "get_document_names"):
            return
        try:
            names = self.metadata_store.get_document_names([c.document_id for c in results])
        except Exception:  # noqa: BLE001 -- naming is enrichment, never a retrieval failure
            logger.debug("Document name lookup failed; sources will carry ids only.", exc_info=True)
            return
        for chunk in results:
            chunk.document_name = names.get(normalize_id(chunk.document_id), chunk.document_name)

    def _hydrate(self, results: list[RetrievedChunk]) -> list[RetrievedChunk]:
        """Fill in the fields the search indexes don't carry (asset path, full
        table markdown, layout box) from the node store, in one batched query."""
        if not results or not hasattr(self.metadata_store, "get_nodes"):
            return results
        # Graph-, entity- and neighbour-expanded chunks already arrive fully
        # hydrated — every expander constructs them from a Chunk.model_dump()
        # that came straight out of the node store.
        needing = [c for c in results if c.retrieved_via not in ("graph", "entity", "neighbor")]
        if not needing:
            return results

        records = {n.chunk_id: n for n in self.metadata_store.get_nodes(
            [c.chunk_id for c in needing]
        )}
        if not records:
            return results

        for chunk in needing:
            record = records.get(chunk.chunk_id)
            if record is None:
                continue
            chunk.node_type = record.node_type
            chunk.node_index = record.node_index
            chunk.section_path = record.section_path
            chunk.caption = record.caption
            chunk.asset_path = record.asset_path
            chunk.table_markdown = record.table_markdown
            chunk.bbox = record.bbox
            chunk.parva = record.parva
            chunk.section_no = record.section_no
            chunk.page_end = record.page_end
        return results

    # -- Fusion ------------------------------------------------------------

    def _rrf_fuse(
        self, dense: list[RetrievedChunk], sparse: list[RetrievedChunk],
        exact: Optional[list[RetrievedChunk]] = None,
    ) -> list[RetrievedChunk]:
        """Reciprocal Rank Fusion: score = sum over sources of w/(k + rank).

        Rank-based, so it is immune to the incompatible score scales of the
        sources (Chroma distance vs. BM25 rank). The optional `exact` list holds
        phrase matches for identifiers in the question; a chunk that contains
        the very code the user typed is worth more than one that merely sounds
        like it, so that source carries `exact_match_weight` (default 2).
        """
        rrf_k = self.settings.rrf_k
        exact_weight = float(getattr(self.settings, "exact_match_weight", 2.0))
        fused: dict[str, list] = {}  # chunk_id -> [score, chunk]

        for source, weight in ((dense, 1.0), (sparse, 1.0), (exact or [], exact_weight)):
            for rank, chunk in enumerate(source):
                entry = fused.setdefault(chunk.chunk_id, [0.0, chunk])
                entry[0] += weight / (rrf_k + rank + 1)

        ranked = sorted(fused.values(), key=lambda x: x[0], reverse=True)
        for score, chunk in ranked:
            chunk.score = round(score, 6)
        logger.debug(
            "RRF fused %d dense + %d sparse into %d unique chunks",
            len(dense), len(sparse), len(ranked),
        )
        return [chunk for _, chunk in ranked]

    def _weighted_fuse(
        self, dense: list[RetrievedChunk], sparse: list[RetrievedChunk]
    ) -> list[RetrievedChunk]:
        """Weighted fusion over min-max normalized, direction-corrected scores.

        Dense scores are Chroma distances (lower = better) and sparse scores
        are inverted BM25 (higher = better), so each source is normalized to
        a [0, 1] relevance (higher = better) within its own result set before
        the weighted sum. A chunk missing from a source contributes 0 there.
        """
        w_dense = self.settings.dense_weight
        w_sparse = self.settings.sparse_weight

        dense_norm = _normalize_scores(dense, lower_is_better=True)
        sparse_norm = _normalize_scores(sparse, lower_is_better=False)

        fused: dict[str, list] = {}  # chunk_id -> [score, chunk]
        for chunk_id, (norm, chunk) in dense_norm.items():
            fused.setdefault(chunk_id, [0.0, chunk])[0] += w_dense * norm
        for chunk_id, (norm, chunk) in sparse_norm.items():
            fused.setdefault(chunk_id, [0.0, chunk])[0] += w_sparse * norm

        ranked = sorted(fused.values(), key=lambda x: x[0], reverse=True)
        for score, chunk in ranked:
            chunk.score = round(score, 6)
        logger.debug(
            "Weighted fused %d dense + %d sparse into %d unique chunks (w_d=%.2f, w_s=%.2f)",
            len(dense), len(sparse), len(ranked), w_dense, w_sparse,
        )
        return [chunk for _, chunk in ranked]


def _normalize_scores(
    chunks: list[RetrievedChunk], lower_is_better: bool
) -> dict[str, tuple[float, RetrievedChunk]]:
    """Min-max normalize a result list to [0, 1] relevance (higher = better).

    When all scores are equal (or there is a single result), every item maps to
    1.0 — they are all equally the best this source could offer.
    """
    if not chunks:
        return {}
    raw = [c.score for c in chunks]
    lo, hi = min(raw), max(raw)
    span = hi - lo
    out: dict[str, tuple[float, RetrievedChunk]] = {}
    for chunk in chunks:
        if span == 0:
            norm = 1.0
        else:
            norm = (chunk.score - lo) / span
            if lower_is_better:
                norm = 1.0 - norm
        out[chunk.chunk_id] = (norm, chunk)
    return out
