"""Redis tier for retrieval: stage caches (dense / sparse / exact) and the final fused ranking.

What is stored is a RANKING, not content: `[chunk_id, score, retrieved_via, ...]`. On a hit the chunks are rebuilt from
the node store, so the text the model sees is always the current text, and the caller's authorization scope is applied
again to what comes back. A stored ranking can therefore go stale in only one way -- it ranks chunks that have since
changed -- and the collection epoch in the key is what rules that out; the rebuild is the second line, not the first.

Why the key looks the way it does (every part is a reason a cached ranking could be wrong for a different request):

    retrieval_version   embedding model@dim, strategy, top-k budgets, RRF/weights, HNSW search ef, expansion,
                        dedup/diversity, routing, exact-match settings (Settings.retrieval_version)
    tenant, collection  isolation; a collection belongs to exactly one tenant
    collection epoch    moves on any upload / update / re-ingest / delete in the collection (durable, see cache_versions)
    access epoch        moves on any grant / revoke / visibility / role change in the tenant
    query               whitespace- and case-normalised, as everywhere else in the platform
    top_k, document_id, modalities, expand flags     the request's own parameters
    scope digest        the exact set of documents the caller may read (None = unrestricted), so two callers with
                        different grants never share an entry even when nothing else differs

An epoch that cannot be read, a store without `get_nodes`, or a `retrieval_version` that is missing all mean "no cache for
this request" -- an unprovable key is never used.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Optional

from app.core import cache_service as cs
from app.core import cache_versions as cv
from app.core.logger import get_logger
from app.db.metadata_normalization import normalize_id
from app.models.schemas import RetrievedChunk
from app.services.retrieval.retrieval_cache import normalize_query

logger = get_logger(__name__)


def scope_digest(allowed_document_ids) -> str:
    """Order-independent digest of the caller's document scope. "*" means unrestricted."""
    if allowed_document_ids is None:
        return "*"
    return cs.stable_hash("scope", *sorted(str(d) for d in allowed_document_ids))


def scope_token(tenant_id: Optional[str], allowed_document_ids) -> str:
    """Who the retrieved candidates were authorized for (tenant + document scope). Stamped on every chunk at the end of
    retrieval so the rerank cache can key on it without the reranker knowing about requests."""
    return cs.stable_hash("security-scope", tenant_id or cv.DEFAULT_TENANT, scope_digest(allowed_document_ids), length=16)


@dataclass
class RetrievalCacheContext:
    """Everything a request needs to build, check and write cache keys, fixed at the start of the request."""

    store: Any
    tenant_id: str
    collection_id: str
    document_id: Optional[str]
    allowed: Optional[frozenset]
    epochs: dict
    coll_scope: str
    acl_scope: str
    version: str
    query_norm: str
    top_k: int
    strategy: str
    modalities: str
    flags: str
    final_key: str = ""

    def stage_key(self, category: str, *params: Any) -> str:
        return cs.get_cache().make_key(
            category, "retrieval-stage", self.version, self.tenant_id, self.collection_id,
            self.epochs[self.coll_scope], self.epochs[self.acl_scope], self.query_norm,
            self.document_id or "-", self.modalities, scope_digest(self.allowed), *params,
        )



def build_context(
    service, query: str, collection_id: str, top_k: int, strategy, document_id, modalities, allowed, access,
    expand_graph, expand_entities,
) -> Optional[RetrievalCacheContext]:
    """The cache context for this request, or None when the Redis tier cannot be used for it (down, disabled, an
    unreadable epoch, a store that cannot rebuild chunks). None means: just run the retrieval."""
    if not (cs.category_enabled(cs.RETRIEVAL_FINAL) or cs.category_enabled(cs.RETRIEVAL_DENSE)):
        return None
    cache = cs.get_cache()
    if not cache.available():
        cs.metrics().count(cs.RETRIEVAL_FINAL, "bypass")
        return None
    settings = service.settings
    version = getattr(settings, "retrieval_version", None)
    store = service.metadata_store
    if not version or not hasattr(store, "get_nodes"):
        return None
    tenant = getattr(access, "tenant_id", None) or cv.DEFAULT_TENANT
    coll_scope, acl_scope = cv.collection_scope(collection_id), cv.acl_scope(tenant)
    epochs = cv.read_epochs(store, [coll_scope, acl_scope])
    if epochs is None:
        cs.metrics().count(cs.RETRIEVAL_FINAL, "bypass")
        return None
    ctx = RetrievalCacheContext(
        store=store, tenant_id=tenant, collection_id=normalize_id(collection_id), document_id=document_id,
        allowed=allowed, epochs=epochs, coll_scope=coll_scope, acl_scope=acl_scope, version=str(version),
        query_norm=normalize_query(query), top_k=int(top_k), strategy=getattr(strategy, "value", str(strategy)),
        modalities=",".join(sorted(m.value if hasattr(m, "value") else str(m) for m in (modalities or []))),
        flags=f"g={expand_graph}|e={expand_entities}",
    )
    ctx.final_key = cache.make_key(
        cs.RETRIEVAL_FINAL, "retrieval-final", ctx.version, ctx.tenant_id, ctx.collection_id,
        epochs[coll_scope], epochs[acl_scope], ctx.query_norm, ctx.top_k, ctx.strategy, ctx.document_id or "-",
        ctx.modalities, scope_digest(allowed), ctx.flags,
    )
    return ctx


# ------------------------------------------------------------------------------------------ encode / rebuild

def encode_chunks(chunks) -> list:
    """A ranking: [id, score, via, graph_parent_id, graph_rel_type]. No text, no document content."""
    return [[c.chunk_id, c.score, c.retrieved_via, c.graph_parent_id, c.graph_rel_type] for c in chunks]


def rebuild_chunks(
    store, entries: Any, *, collection_id: str, document_id: Optional[str], allowed, scope: Any = None,
) -> Optional[list[RetrievedChunk]]:
    """Chunks for a stored ranking, built from the CURRENT node store, or None if the ranking does not fit.

    None (a miss) when: an id no longer resolves, a chunk is outside the requested collection or document, or the
    caller's scope no longer covers it. `scope` is an extra document set to confine to (sparse stages searched within a
    routed subset). Nothing partial is ever returned -- a ranking with a hole in it is a different ranking.
    """
    if not isinstance(entries, list):
        return None
    if not entries:
        return []
    try:
        ids = [str(e[0]) for e in entries]
        nodes = {n.chunk_id: n for n in store.get_nodes(ids)}
    except Exception:  # noqa: BLE001
        logger.debug("Node store lookup failed while rebuilding a cached ranking.", exc_info=True)
        return None
    wanted_collection = normalize_id(collection_id)
    out: list[RetrievedChunk] = []
    for entry in entries:
        try:
            chunk_id, score, via, parent, rel = entry[0], float(entry[1]), entry[2], entry[3], entry[4]
        except (IndexError, TypeError, ValueError):
            return None
        node = nodes.get(normalize_id(chunk_id))
        if node is None or normalize_id(node.collection_id) != wanted_collection:
            return None
        if document_id and normalize_id(node.document_id) != normalize_id(document_id):
            return None
        if allowed is not None and node.document_id not in allowed:
            return None
        if scope is not None and node.document_id not in scope:
            return None
        out.append(RetrievedChunk(
            **node.model_dump(), score=score, retrieved_via=str(via or "search"),
            graph_parent_id=parent, graph_rel_type=rel,
        ))
    return out


class _Stopwatch:
    def __init__(self) -> None:
        self.t0 = time.perf_counter()

    def ms(self) -> float:
        return (time.perf_counter() - self.t0) * 1000.0
