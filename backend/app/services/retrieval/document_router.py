"""
Document-level routing: choose WHICH documents to search before searching
their chunks.

    query ─> document centroids ─> top-N documents ─> chunk retrieval

What this is and is not, measured on this deployment rather than assumed:

  It is a PRECISION mechanism. On a corpus of many documents, chunk-level
  similarity happily pulls a paragraph out of an unrelated document that
  happens to share vocabulary. Restricting to the documents whose overall
  content matches the question removes that class of distractor, which shows up
  as higher context precision and a cleaner prompt.

  It is NOT a latency mechanism in this stack, and the code does not pretend
  otherwise. The intuition "search fewer chunks, go faster" assumes the vector
  index can cheaply restrict to a document subset. In Chroma that restriction
  is a metadata filter, and a filtered query costs O(matched set) — measured at
  ~0.08 ms per matched vector against 4.5 ms for an unfiltered HNSW search over
  the whole partition. Filtering to a subset is therefore slower than not
  filtering at all for any subset above ~50 vectors. The scalability fix here
  was index partitioning (see app/db/vector_store.py), not routing.

  So routing is applied WITHOUT reintroducing a vector-side filter: the dense
  search runs unfiltered over the partition with a small over-fetch, and routed
  documents are enforced when the results come back. The sparse side, where a
  document filter IS cheap (an indexed SQLite column), takes the restriction
  directly.

Off by default and inert below `routing_min_documents`: on a two-document
collection there is nothing to route between, and engaging would only cost a
centroid scan.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from app.core.config import get_settings
from app.core.logger import get_logger

logger = get_logger(__name__)


@dataclass
class RoutingDecision:
    """Which documents the query was routed to, and why."""

    engaged: bool = False
    document_ids: frozenset[str] = field(default_factory=frozenset)
    scores: dict[str, float] = field(default_factory=dict)
    candidate_documents: int = 0
    reason: str = ""

    def telemetry(self) -> dict:
        top = sorted(self.scores.items(), key=lambda kv: kv[1], reverse=True)[:5]
        return {
            "engaged": self.engaged,
            "candidate_documents": self.candidate_documents,
            "routed_documents": len(self.document_ids),
            "reason": self.reason,
            "top_scores": [{"document_id": d, "score": round(s, 4)} for d, s in top],
        }


def cosine(a: list[float], b: list[float]) -> float:
    """Cosine similarity of two plain float lists.

    Written out rather than reaching for numpy because the router is called
    once per query over a handful of centroids; converting to arrays costs more
    than the arithmetic saves at that size, and this keeps the module free of a
    numpy import for callers that never route.
    """
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = norm_a = norm_b = 0.0
    for x, y in zip(a, b):
        dot += x * y
        norm_a += x * x
        norm_b += y * y
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return dot / (math.sqrt(norm_a) * math.sqrt(norm_b))


def centroid(vectors: list[list[float]]) -> list[float]:
    """L2-normalized mean of a document's chunk embeddings.

    Normalized so a long document's centroid is directly comparable to a short
    one's — without it, cosine against an unnormalized mean would systematically
    favour documents whose chunks point in a consistent direction, which is a
    property of length and homogeneity rather than of relevance.
    """
    if not vectors:
        return []
    dimension = len(vectors[0])
    total = [0.0] * dimension
    used = 0
    for vector in vectors:
        if len(vector) != dimension:
            continue
        for i, value in enumerate(vector):
            total[i] += value
        used += 1
    if not used:
        return []
    mean = [v / used for v in total]
    norm = math.sqrt(sum(v * v for v in mean))
    if norm <= 0.0:
        return mean
    return [v / norm for v in mean]


class DocumentRouter:
    def __init__(self, metadata_store, settings=None):
        self.metadata_store = metadata_store
        self.settings = settings or get_settings()

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "document_routing_enabled", False))

    def route(
        self, query_embedding: list[float], collection_id: str,
        allowed_document_ids: Optional[frozenset[str]] = None,
    ) -> RoutingDecision:
        """Pick the documents worth searching for this query.

        `allowed_document_ids` is applied FIRST, not last: routing must never
        surface the existence of a document the caller may not read, not even
        as a score in a trace.
        """
        if not self.enabled:
            return RoutingDecision(reason="disabled")
        if not query_embedding:
            return RoutingDecision(reason="no query embedding")
        if not hasattr(self.metadata_store, "list_document_profiles"):
            return RoutingDecision(reason="store has no document profiles")

        try:
            profiles = self.metadata_store.list_document_profiles(
                collection_id, getattr(self.settings, "embedding_version", None),
            )
        except Exception:  # noqa: BLE001 — routing is an optimisation, never fatal
            logger.warning("Document routing lookup failed; searching all documents.", exc_info=True)
            return RoutingDecision(reason="profile lookup failed")

        if allowed_document_ids is not None:
            profiles = [p for p in profiles if p["document_id"] in allowed_document_ids]

        minimum = int(getattr(self.settings, "routing_min_documents", 20))
        if len(profiles) < minimum:
            return RoutingDecision(
                candidate_documents=len(profiles),
                reason=f"below routing_min_documents ({len(profiles)} < {minimum})",
            )

        top_n = max(1, int(getattr(self.settings, "routing_top_documents", 10)))
        scored = sorted(
            ((p["document_id"], cosine(query_embedding, p["centroid"])) for p in profiles),
            key=lambda kv: kv[1], reverse=True,
        )
        chosen = scored[:top_n]
        logger.info(
            "Document routing: %d candidate document(s) -> top %d (best score %.4f).",
            len(profiles), len(chosen), chosen[0][1] if chosen else 0.0,
        )
        return RoutingDecision(
            engaged=True,
            document_ids=frozenset(d for d, _ in chosen),
            scores=dict(chosen),
            candidate_documents=len(profiles),
            reason=f"routed to top {len(chosen)} of {len(profiles)}",
        )

    def overfetch_factor(self) -> float:
        """How much deeper the dense search must go so that, after routed
        documents are enforced on the results, the pool is still the requested
        depth. 1.0 when routing is off."""
        if not self.enabled:
            return 1.0
        return max(1.0, float(getattr(self.settings, "routing_overfetch", 3.0)))


def build_profile_from_embeddings(
    document_id: str, collection_id: str, embeddings: list[list[float]],
    embedding_version: str, tenant_id: str = "default", title: str = "",
    section_paths: Optional[list[str]] = None,
) -> Optional[dict]:
    """Assemble the row `upsert_document_profile` expects, or None when the
    document has nothing to profile."""
    vector = centroid(embeddings)
    if not vector:
        return None
    return {
        "document_id": document_id,
        "collection_id": collection_id,
        "centroid": vector,
        "chunk_count": len(embeddings),
        "embedding_version": embedding_version,
        "tenant_id": tenant_id,
        "title": title,
        # Capped: a profile row is a routing hint, not a second copy of the
        # document's structure.
        "section_paths": sorted({s for s in (section_paths or []) if s})[:50],
    }
