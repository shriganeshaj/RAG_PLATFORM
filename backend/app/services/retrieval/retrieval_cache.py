"""
Versioned TTL caches for retrieval and reranking.

The hazard a RAG cache has to be designed around is not staleness of content —
it is staleness of CONFIGURATION. A cached result produced under a different
embedding model, a different fusion setting, or a different reranker is not a
slightly-old answer, it is a wrong one, and it will be served confidently
forever. So every key here is built from a `version` string that hashes
everything capable of changing the result (Settings.retrieval_version /
Settings.reranker_version). A settings change therefore changes the key rather
than invalidating anything — old entries simply become unreachable and age out.

The keys also carry the TENANT and the authorization scope. Two users with
different document permissions asking the same question in the same collection
must never share a cache entry; that would be a permission bypass with a
latency graph to justify it.

Implementation is an in-process LRU with a TTL — the same deployment
assumption the rest of this platform already makes (one process, SQLite,
in-process ingestion pool). It is deliberately swap-shaped: `TTLCache` is the
only thing the services touch, so pointing it at Redis for a multi-replica
deployment is a change to this file alone.
"""
from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Iterable, Optional


@dataclass
class CacheStats:
    hits: int = 0
    misses: int = 0
    evictions: int = 0
    expirations: int = 0

    @property
    def hit_rate(self) -> float:
        total = self.hits + self.misses
        return (self.hits / total) if total else 0.0

    def as_dict(self) -> dict:
        return {
            "hits": self.hits, "misses": self.misses, "evictions": self.evictions,
            "expirations": self.expirations, "hit_rate": round(self.hit_rate, 4),
        }


class TTLCache:
    """Thread-safe LRU with per-entry expiry.

    Thread-safe because retrieval runs sources on a small thread pool and
    FastAPI serves requests on many threads; an unlocked OrderedDict corrupts
    under concurrent `move_to_end`.

    Entries may carry TAGS (a collection id, a document id). Keys are opaque
    hashes, so without tags there is no way to say "drop everything that was
    computed from document X" - and a deleted document must stop being served
    immediately, not when the TTL happens to lapse.
    """

    def __init__(self, maxsize: int = 512, ttl_seconds: float = 300.0):
        self.maxsize = max(0, int(maxsize))
        self.ttl_seconds = float(ttl_seconds)
        self._entries: "OrderedDict[str, tuple[float, Any]]" = OrderedDict()
        self._tag_keys: dict[str, set[str]] = {}
        self._key_tags: dict[str, frozenset[str]] = {}
        self._lock = threading.Lock()
        self.stats = CacheStats()

    def _forget_locked(self, key: str) -> None:
        for tag in self._key_tags.pop(key, ()):
            keys = self._tag_keys.get(tag)
            if keys is not None:
                keys.discard(key)
                if not keys:
                    del self._tag_keys[tag]

    def get(self, key: str) -> Optional[Any]:
        if self.maxsize <= 0:
            return None
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                self.stats.misses += 1
                return None
            expires_at, value = entry
            if expires_at < now:
                del self._entries[key]
                self._forget_locked(key)
                self.stats.expirations += 1
                self.stats.misses += 1
                return None
            self._entries.move_to_end(key)
            self.stats.hits += 1
            return value

    def put(self, key: str, value: Any, tags: Iterable[str] = ()) -> None:
        if self.maxsize <= 0:
            return
        with self._lock:
            self._forget_locked(key)
            self._entries[key] = (time.monotonic() + self.ttl_seconds, value)
            self._entries.move_to_end(key)
            tag_set = frozenset(tags)
            if tag_set:
                self._key_tags[key] = tag_set
                for tag in tag_set:
                    self._tag_keys.setdefault(tag, set()).add(key)
            while len(self._entries) > self.maxsize:
                evicted, _ = self._entries.popitem(last=False)
                self._forget_locked(evicted)
                self.stats.evictions += 1

    def invalidate_tag(self, tag: str) -> int:
        """Drop every entry carrying `tag`; returns how many were dropped."""
        with self._lock:
            keys = list(self._tag_keys.get(tag, ()))
            for key in keys:
                self._entries.pop(key, None)
                self._forget_locked(key)
            return len(keys)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._tag_keys.clear()
            self._key_tags.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


def collection_tag(collection_id: str) -> str:
    return f"collection:{collection_id}"


def document_tag(document_id: str) -> str:
    return f"document:{document_id}"


def normalize_query(query: str) -> str:
    """Collapse whitespace and case so trivially different spellings of the
    same question share an entry. Deliberately NOT stemming or stripping
    punctuation: "What is X?" and "What is X" should share a key, but
    "cost" and "costs" are different questions to a lexical retriever."""
    return " ".join((query or "").split()).lower()


def _digest(parts: list[str]) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:32]


def retrieval_cache_key(
    *, tenant_id: str, collection_id: str, query: str, version: str,
    top_k: int, strategy: str, document_id: Optional[str] = None,
    modalities: Optional[list] = None, allowed_document_ids: Optional[frozenset[str]] = None,
    extra: Optional[dict] = None,
) -> str:
    """Key for one retrieval result.

    `allowed_document_ids` is hashed into the key, not ignored: it is what makes
    the cache permission-aware. Two callers with different document grants
    produce different keys even for an identical question, so a cache hit can
    never widen someone's access.
    """
    parts = [
        "retrieval", version, tenant_id, collection_id,
        normalize_query(query), str(top_k), strategy, document_id or "-",
        ",".join(sorted(m.value if hasattr(m, "value") else str(m) for m in (modalities or []))),
        # Sorted so set iteration order cannot produce two keys for one scope.
        _digest(sorted(allowed_document_ids)) if allowed_document_ids is not None else "*",
    ]
    if extra:
        parts.extend(f"{k}={extra[k]}" for k in sorted(extra))
    return _digest(parts)


def rerank_cache_key(
    *, query: str, candidate_ids: list[str], version: str, top_k: Optional[int],
    scope: Iterable[str] = (),
) -> str:
    """Key for one rerank result.

    Candidate ids are hashed IN ORDER: the reranker sees a numbered list and its
    output is a scoring of that specific presentation, so two different orders
    of the same candidates are genuinely two different inputs.

    `scope` is the set of collections the candidates came from. Chunk ids are
    already unique per document, so this is belt and braces rather than the
    mechanism - but a cache that is only safe because of an id-generation
    convention is one convention change away from serving one tenant's ranking
    to another, and the cost of saying so in the key is nothing.
    """
    return _digest([
        "rerank", version, normalize_query(query), str(top_k or "-"),
        ",".join(sorted(set(scope))), *candidate_ids,
    ])


class RetrievalCaches:
    """The process-wide cache set, so telemetry can report one hit-rate per
    layer rather than each service owning a private, invisible cache."""

    def __init__(self, settings=None):
        from app.core.config import get_settings

        settings = settings or get_settings()
        self.enabled = bool(getattr(settings, "cache_enabled", True))
        self.retrieval = TTLCache(
            maxsize=getattr(settings, "retrieval_cache_size", 512) if self.enabled else 0,
            ttl_seconds=getattr(settings, "retrieval_cache_ttl_seconds", 300.0),
        )
        self.rerank = TTLCache(
            maxsize=getattr(settings, "rerank_cache_size", 512) if self.enabled else 0,
            ttl_seconds=getattr(settings, "rerank_cache_ttl_seconds", 300.0),
        )

    def stats(self) -> dict:
        return {
            "enabled": self.enabled,
            "retrieval": {**self.retrieval.stats.as_dict(), "size": len(self.retrieval)},
            "rerank": {**self.rerank.stats.as_dict(), "size": len(self.rerank)},
        }

    def clear(self) -> None:
        self.retrieval.clear()
        self.rerank.clear()

    def invalidate_collection(self, collection_id: str) -> None:
        """Forget every cached result computed from this knowledge base. Called
        when documents are added or removed, so a search never answers from an
        index that no longer exists."""
        self.retrieval.invalidate_tag(collection_tag(collection_id))
        self.rerank.invalidate_tag(collection_tag(collection_id))

    def invalidate_document(self, document_id: str) -> None:
        """Forget every cached result that contains a chunk of this document. A
        deleted document must not be served from cache for the rest of the TTL."""
        self.retrieval.invalidate_tag(document_tag(document_id))
        self.rerank.invalidate_tag(document_tag(document_id))


_caches: Optional[RetrievalCaches] = None


def get_caches() -> RetrievalCaches:
    global _caches
    if _caches is None:
        _caches = RetrievalCaches()
    return _caches


def invalidate_collection_cache(collection_id: str) -> None:
    """Module-level convenience for write paths (ingest/delete) that do not hold
    a cache handle. Never raises: a cache that cannot be flushed must not fail a
    delete, and an unbuilt cache has nothing to flush."""
    try:
        if _caches is not None:
            _caches.invalidate_collection(collection_id)
    except Exception:  # noqa: BLE001
        pass


def invalidate_document_cache(document_id: str) -> None:
    try:
        if _caches is not None:
            _caches.invalidate_document(document_id)
    except Exception:  # noqa: BLE001
        pass


def reset_caches() -> None:
    """Drop the process-wide caches. Used by tests and by the reindex script,
    which changes the embedding version underneath a running process."""
    global _caches
    _caches = None
