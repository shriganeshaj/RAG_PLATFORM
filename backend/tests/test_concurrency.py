"""
Concurrency (§34): many users retrieving, ingesting and caching at once.

Every shared structure this upgrade added is reachable from more than one
thread — the retrieval thread pool fans out per request, FastAPI serves
requests on many threads, and the ingestion pool writes while requests read. A
data race in any of them shows up in production as an intermittent wrong answer
rather than a crash, so each is exercised under real contention here rather than
argued about.
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from app.db.metadata_store import MetadataStore
from app.db.vector_store import ChromaVectorStore, hnsw_metadata
from app.models.schemas import Chunk, RetrievalStrategy, RetrievedChunk
from app.services.retrieval.retrieval_cache import TTLCache, retrieval_cache_key
from app.services.retrieval.retrieval_service import RetrievalService

USERS = 16
ROUNDS = 12


def _hnsw_settings():
    return SimpleNamespace(hnsw_space="ip", hnsw_construction_ef=200, hnsw_m=32, hnsw_search_ef=100)


def _retrieval_settings(**overrides):
    base = dict(
        retrieval_strategy=RetrievalStrategy.HYBRID_RRF.value,
        retrieval_candidate_k=10, rrf_k=60, dense_weight=0.5, sparse_weight=0.5,
        embedding_version="test@3", retrieval_timeout_ms=10_000,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


# ── The TTL cache under contention ──────────────────────────────────────────

def test_ttl_cache_survives_concurrent_readers_and_writers():
    """An unlocked OrderedDict corrupts under concurrent move_to_end."""
    cache = TTLCache(maxsize=64, ttl_seconds=60)
    errors: list[Exception] = []

    def worker(worker_id: int) -> None:
        try:
            for i in range(400):
                key = f"k{(worker_id * 7 + i) % 128}"
                cache.put(key, worker_id)
                cache.get(key)
                cache.get("absent")
        except Exception as exc:  # noqa: BLE001 — recorded, then asserted on
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=USERS) as pool:
        list(pool.map(worker, range(USERS)))

    assert errors == []
    assert len(cache) <= 64, "the size bound must hold under contention"


def test_cache_never_exceeds_its_bound_under_concurrent_eviction():
    cache = TTLCache(maxsize=8, ttl_seconds=60)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda i: [cache.put(f"k{i}-{j}", j) for j in range(50)], range(8)))
    assert len(cache) == 8


# ── Simultaneous retrieval ──────────────────────────────────────────────────

class _ConcurrentVectorStore:
    """Returns per-collection results and counts concurrent entries, so a test
    can assert the fan-out actually overlapped rather than serialising."""

    def __init__(self, by_collection: dict[str, list[RetrievedChunk]]):
        self._by_collection = by_collection
        self.max_concurrent = 0
        self._active = 0
        self._lock = threading.Lock()

    def search(self, query_embedding, top_k, collection_id, document_id=None,
               embedding_version=None, node_types=None):
        with self._lock:
            self._active += 1
            self.max_concurrent = max(self.max_concurrent, self._active)
        try:
            # A real vector search blocks on I/O for milliseconds. Returning
            # instantly would let every call complete before the next starts,
            # so `max_concurrent` would read 1 regardless of whether the
            # fan-out is parallel — measuring the fake instead of the pipeline.
            time.sleep(0.02)
            return [c.model_copy(deep=True) for c in self._by_collection.get(collection_id, [])]
        finally:
            with self._lock:
                self._active -= 1


class _ConcurrentMetadataStore:
    def __init__(self, by_collection: dict[str, list[RetrievedChunk]]):
        self._by_collection = by_collection

    def search_fts(self, query, collection_id, document_id=None, top_k=10,
                   node_types=None, document_ids=None):
        results = self._by_collection.get(collection_id, [])
        if document_ids is not None:
            allowed = set(document_ids)
            results = [c for c in results if c.document_id in allowed]
        return [c.model_copy(deep=True) for c in results]


def _chunk(chunk_id, collection_id, document_id="d1") -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id, document_id=document_id, collection_id=collection_id,
        page_number=1, text=f"content of {chunk_id}", score=1.0,
    )


def test_simultaneous_users_never_see_each_others_results():
    """The core isolation property, under real concurrency: a result set must
    depend only on the collection the caller asked for."""
    by_collection = {
        f"coll_{i}": [_chunk(f"c{i}_{j}", f"coll_{i}") for j in range(5)]
        for i in range(USERS)
    }
    vector_store = _ConcurrentVectorStore(by_collection)
    service = RetrievalService(
        vector_store, _ConcurrentMetadataStore(by_collection), settings=_retrieval_settings()
    )

    def query(user: int) -> set[str]:
        seen: set[str] = set()
        for _ in range(ROUNDS):
            chunks = service.retrieve(
                query=f"question from user {user}",
                collection_id=f"coll_{user}", top_k=5,
            )
            seen.update(c.collection_id for c in chunks)
        return seen

    with ThreadPoolExecutor(max_workers=USERS) as pool:
        results = list(pool.map(query, range(USERS)))

    for user, collections in enumerate(results):
        assert collections == {f"coll_{user}"}, (
            f"user {user} saw {collections - {f'coll_{user}'}}"
        )
    assert vector_store.max_concurrent > 1, "the fan-out did not actually overlap"


def test_concurrent_authorized_scopes_do_not_bleed_through_the_cache():
    """A cache hit must never widen access: two callers with different document
    grants, asking the identical question at the same time, must get different
    result sets."""
    from app.auth.authorization import AccessScope
    from app.services.retrieval.retrieval_cache import reset_caches

    reset_caches()
    chunks = [_chunk("open", "coll_1", "doc_open"), _chunk("secret", "coll_1", "doc_secret")]
    by_collection = {"coll_1": chunks}
    service = RetrievalService(
        _ConcurrentVectorStore(by_collection), _ConcurrentMetadataStore(by_collection),
        settings=_retrieval_settings(
            cache_enabled=True, retrieval_version="v1",
            retrieval_cache_size=64, retrieval_cache_ttl_seconds=60,
        ),
    )

    def query(allowed: frozenset) -> list[set[str]]:
        scope = AccessScope(
            tenant_id="t", collection_id="coll_1", allowed_document_ids=allowed
        )
        return [
            {c.document_id for c in service.retrieve(
                query="the same question", collection_id="coll_1", top_k=5, access=scope,
            )}
            for _ in range(ROUNDS)
        ]

    restricted = frozenset({"doc_open"})
    full = frozenset({"doc_open", "doc_secret"})
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [
            pool.submit(query, restricted if i % 2 == 0 else full) for i in range(8)
        ]
        outcomes = [(i % 2 == 0, f.result()) for i, f in enumerate(futures)]

    for is_restricted, rounds in outcomes:
        for documents in rounds:
            if is_restricted:
                assert "doc_secret" not in documents, "cache hit leaked a restricted document"
            else:
                assert documents == {"doc_open", "doc_secret"}
    reset_caches()


# ── Simultaneous ingestion ──────────────────────────────────────────────────

def test_concurrent_writes_to_the_vector_store_lose_nothing(tmp_path):
    store = ChromaVectorStore(
        str(tmp_path / "chroma"), hnsw_metadata(_hnsw_settings()),
        partitioned=True, default_embedding_version="test@3",
    )

    def ingest(document_index: int) -> None:
        chunks = [
            Chunk(
                chunk_id=f"d{document_index}_c{i}", document_id=f"doc_{document_index}",
                collection_id=f"coll_{document_index % 4}", page_number=1,
                text=f"chunk {i} of document {document_index}",
            )
            for i in range(10)
        ]
        embeddings = [
            [float(document_index), float(i), 1.0] for i in range(10)
        ]
        store.add(chunks, embeddings, embedding_version="test@3")

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(ingest, range(USERS)))

    assert store.count() == USERS * 10
    by_collection = {p["collection_id"]: p["count"] for p in store.list_partitions()}
    assert by_collection == {f"coll_{i}": 40 for i in range(4)}


def test_concurrent_metadata_writes_and_reads_do_not_deadlock(tmp_path):
    """Every MetadataStore write serialises behind one global lock; a reader
    holding it while a writer waits is how this store would deadlock."""
    metadata = MetadataStore(str(tmp_path / "meta.db"))
    errors: list[Exception] = []

    def writer(index: int) -> None:
        try:
            metadata.add_nodes([
                Chunk(chunk_id=f"n{index}_{i}", document_id=f"doc_{index}",
                      collection_id="c1", page_number=1, text=f"node {i}", node_index=i)
                for i in range(20)
            ])
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def reader(_: int) -> None:
        try:
            for _ in range(20):
                metadata.list_nodes(collection_id="c1", limit=10)
                metadata.get_neighbor_nodes([("doc_0", 5)], window=1)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=USERS) as pool:
        futures = [
            pool.submit(writer if i % 2 == 0 else reader, i) for i in range(USERS)
        ]
        for future in futures:
            future.result(timeout=60)

    assert errors == []
    assert len(metadata.list_nodes(collection_id="c1")) == (USERS // 2) * 20


def test_cache_key_generation_is_thread_safe_and_deterministic():
    """Two threads building a key for the same request must agree, or the cache
    silently partitions and never hits."""
    keys: set[str] = set()
    lock = threading.Lock()

    def build(_: int) -> None:
        key = retrieval_cache_key(
            tenant_id="t", collection_id="c", query="  Same   Question? ",
            version="v1", top_k=5, strategy="hybrid_rrf",
            allowed_document_ids=frozenset({"d1", "d2", "d3"}),
        )
        with lock:
            keys.add(key)

    with ThreadPoolExecutor(max_workers=USERS) as pool:
        list(pool.map(build, range(64)))
    assert len(keys) == 1
