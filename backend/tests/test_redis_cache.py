"""Redis cache tier: embeddings, retrieval stages + final ranking, rerank order, answer cache, invalidation, failure modes.

Runs against a REAL Redis (the one from docker-compose.yml, port 6380; override with TEST_REDIS_URL) and is skipped when none
is reachable, exactly like tests/test_redis_layer.py. Every test uses its own random key prefix and removes only that prefix.
SQLite is real (a tmp MetadataStore); the vector index and the model boundary are faked, so the tests exercise the cache's own
logic -- keys, epochs, rebuild + re-authorization, single-flight, fallbacks -- not Chroma or a network.
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.auth.authorization import AccessScope
from app.auth.rbac import Permission, Role
from app.core import cache_service as cs
from app.core import cache_versions as cv
from app.core import llm_client
from app.core.config import get_settings
from app.db import metadata_store as metadata_store_module
from app.db.metadata_store import MetadataStore
from app.models.schemas import (
    Chunk, Collection, Document, DocumentStatus, EvidenceItem, GroundingInfo, MCPDecisionResult, RetrievalStrategy,
    RetrievedChunk, SourceAttribution,
)
from app.services import answer_cache
from app.services.reranking.reranker_service import LLMReranker
from app.services.retrieval import retrieval_redis_cache as rrc
from app.services.retrieval.retrieval_service import RetrievalService

REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://127.0.0.1:6380/15")
COLL = "coll1"
BACKEND = Path(__file__).resolve().parent.parent


def _reachable() -> bool:
    try:
        import redis

        redis.Redis.from_url(REDIS_URL, socket_connect_timeout=0.5).ping()
        return True
    except Exception:  # noqa: BLE001
        return False


needs_redis = pytest.mark.skipif(not _reachable(), reason=f"no Redis at {REDIS_URL}")


# ---------------------------------------------------------------------------------------------- fixtures

_BASE_SETTINGS = {
    "cache_enabled": True, "cache_redis_enabled": True, "cache_singleflight_enabled": True,
    "cache_cross_worker_singleflight": True, "cache_embedding_enabled": True, "cache_retrieval_stages_enabled": True,
    "cache_retrieval_final_enabled": True, "cache_rerank_enabled": True, "answer_cache_enabled": False,
    "cache_redis_connect_timeout_ms": 250, "cache_redis_socket_timeout_ms": 500, "cache_redis_cooldown_s": 5.0,
    "cache_ttl_jitter": 0.0, "cache_max_value_bytes": 262_144,
    # keep the retrieval pipeline minimal and deterministic
    "document_routing_enabled": False, "graph_expansion_enabled": False, "parent_expansion_enabled": False,
    "entity_expansion_enabled": False, "dedup_enabled": False, "exact_match_enabled": False,
    "multimodal_enabled": False, "retrieval_timeout_ms": 5000, "vector_search_timeout_ms": 5000,
    "embedding_timeout_ms": 5000, "rerank_timeout_ms": 5000, "rerank_min_score": 0.0, "embedding_dim": 3,
}


@pytest.fixture
def cfg(monkeypatch):
    settings = get_settings()
    prefix = f"tc{uuid.uuid4().hex[:8]}:"
    for name, value in {**_BASE_SETTINGS, "redis_url": REDIS_URL, "redis_key_prefix": prefix}.items():
        monkeypatch.setattr(settings, name, value, raising=False)
    cs.get_cache().reset_for_tests()
    llm_client._embed_query_cached.cache_clear()
    answer_cache.reset_for_tests()
    yield settings
    try:
        import redis

        client = redis.Redis.from_url(REDIS_URL, socket_connect_timeout=0.5)
        for key in client.scan_iter(match=prefix + "*"):
            client.delete(key)
    except Exception:  # noqa: BLE001
        pass
    cs.get_cache().reset_for_tests()
    llm_client._embed_query_cached.cache_clear()


def _redis():
    import redis

    return redis.Redis.from_url(REDIS_URL, socket_connect_timeout=0.5)


def _keys(cfg, category: str | None = None) -> list[bytes]:
    pattern = f"{cfg.redis_key_prefix}cache:v{cs.SCHEMA}:{category or '*'}:*"
    return [k for k in _redis().scan_iter(match=pattern) if not k.endswith(b":lk")]


def mk_chunk(cid, doc="d1", text=None, coll=COLL, idx=0) -> Chunk:
    return Chunk(chunk_id=cid, document_id=doc, collection_id=coll, page_number=1,
                 text=text or f"alpha text of {cid}", node_index=idx)


class FakeVector:
    """Stands in for Chroma: returns what it holds for the collection, counts calls, can be slowed or broken."""

    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.calls = 0
        self.delay = 0.0
        self.error: Exception | None = None
        self._lock = threading.Lock()

    def search(self, query_embedding, top_k, collection_id, document_id=None, embedding_version=None,
               node_types=None, **kwargs):
        with self._lock:
            self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            raise self.error
        rows = [c for c in self.chunks if c.collection_id == collection_id and (not document_id or c.document_id == document_id)]
        if kwargs.get("document_ids") is not None:
            rows = [c for c in rows if c.document_id in kwargs["document_ids"]]
        return [RetrievedChunk(**c.model_dump(), score=0.1 + 0.01 * i, retrieved_via="dense") for i, c in enumerate(rows[:top_k])]

    def delete_document(self, document_id):
        self.chunks = [c for c in self.chunks if c.document_id != document_id]


@pytest.fixture
def world(cfg, monkeypatch, tmp_path):
    monkeypatch.setattr("app.services.retrieval.retrieval_service.embed_text", lambda q: [0.1, 0.2, 0.3])
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_collection(Collection(id=COLL, name="c"))
    for doc in ("d1", "d2"):
        store.create_document(Document(id=doc, collection_id=COLL, filename=f"{doc}.txt", status=DocumentStatus.READY))
    chunks = [mk_chunk("c1", "d1"), mk_chunk("c2", "d1", idx=1), mk_chunk("c3", "d2"), mk_chunk("c4", "d2", idx=1)]
    store.add_nodes(chunks)
    store.add_chunks_to_fts(chunks)
    vector = FakeVector(chunks)
    return SimpleNamespace(
        store=store, vector=vector, service=RetrievalService(vector, store, cfg), chunks=chunks, tmp_path=tmp_path,
    )


def retrieve(world, query="alpha", top_k=4, access=None, **kw):
    return world.service.retrieve_multimodal(
        query=query, collection_id=COLL, top_k=top_k, strategy=RetrievalStrategy.HYBRID_RRF, access=access, **kw,
    )


def sig(result):
    return [(c.chunk_id, c.score, c.retrieved_via, c.text, c.document_name) for c in result.chunks]


def counters(category):
    return cs.metrics().snapshot()["categories"][category]


# ============================================================================== 1-2. embedding cache

@needs_redis
def test_embedding_miss_then_hit_through_redis_not_the_process_lru(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(llm_client, "embed_texts", lambda texts: (calls.append(texts), [[0.5, 0.0, 0.75]])[1])
    first, source1 = llm_client.embed_text_with_source("what is x")
    assert source1 == "miss" and calls == [["what is x"]]
    llm_client._embed_query_cached.cache_clear()                # forget the process-local copy: this must come from Redis
    second, source2 = llm_client.embed_text_with_source("what is x")
    assert source2 == "hit" and len(calls) == 1 and second == first
    assert counters(cs.EMBEDDING)["hit"] == 1 and counters(cs.EMBEDDING)["write"] == 1
    _vec, source3 = llm_client.embed_text_with_source("what is x")      # now the in-process LRU
    assert source3 == "l1" and len(calls) == 1


@needs_redis
def test_embedding_is_never_reused_across_model_versions(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(llm_client, "embed_texts", lambda texts: (calls.append(1), [[0.5, 0.0, 0.75]])[1])
    llm_client.embed_text("same words")
    llm_client._embed_query_cached.cache_clear()
    monkeypatch.setattr(cfg, "embedding_model", "some/other-model", raising=False)
    llm_client.embed_text("same words")
    assert len(calls) == 2, "a different embedding model must not be served the old model's vector"
    monkeypatch.setattr(cfg, "embedding_dim", 4, raising=False)
    monkeypatch.setattr(llm_client, "embed_texts", lambda texts: (calls.append(1), [[0.5, 0.5, 0.5, 0.5]])[1])
    llm_client._embed_query_cached.cache_clear()
    llm_client.embed_text("same words")
    assert len(calls) == 3, "a different dimension is a different key"
    assert len(_keys(cfg, cs.EMBEDDING)) == 3


@needs_redis
def test_embedding_entry_with_the_wrong_dimension_is_rejected_and_recomputed(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(llm_client, "embed_texts", lambda texts: (calls.append(1), [[0.5, 0.0, 0.75]])[1])
    llm_client.embed_text("q")
    (key,) = _keys(cfg, cs.EMBEDDING)
    _redis().set(key, cs._dumps(cs.EMBEDDING, cs.encode_vector([1.0, 0.0]), {}), ex=60)   # 2-d under a 3-d key
    llm_client._embed_query_cached.cache_clear()
    vec = llm_client.embed_text("q")
    assert len(calls) == 2 and vec == pytest.approx([0.5, 0.0, 0.75])
    assert counters(cs.EMBEDDING)["stale"] == 1


@needs_redis
def test_failed_or_incomplete_embeddings_are_not_cached(cfg, monkeypatch):
    def boom(texts):
        raise RuntimeError("endpoint down")

    monkeypatch.setattr(llm_client, "embed_texts", boom)
    with pytest.raises(RuntimeError):
        llm_client.embed_text("q")
    assert _keys(cfg, cs.EMBEDDING) == []
    monkeypatch.setattr(llm_client, "embed_texts", lambda texts: [[0.0, 0.0, 0.0]])       # all-zero: not a real embedding
    llm_client._embed_query_cached.cache_clear()
    llm_client.embed_text("q")
    monkeypatch.setattr(llm_client, "embed_texts", lambda texts: [[float("nan"), 0.1, 0.2]])
    llm_client._embed_query_cached.cache_clear()
    llm_client.embed_text("q2")
    monkeypatch.setattr(llm_client, "embed_texts", lambda texts: [[0.1, 0.2]])             # wrong length
    llm_client._embed_query_cached.cache_clear()
    llm_client.embed_text("q3")
    assert _keys(cfg, cs.EMBEDDING) == []


@needs_redis
def test_concurrent_identical_embedding_requests_make_one_model_call(cfg, monkeypatch):
    calls = []

    def slow(texts):
        calls.append(1)
        time.sleep(0.4)
        return [[0.5, 0.0, 0.75]]

    monkeypatch.setattr(llm_client, "embed_texts", slow)
    out = []
    threads = [threading.Thread(target=lambda: out.append(llm_client.embed_text("burst"))) for _ in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(calls) == 1 and len(out) == 10 and all(v == out[0] for v in out)
    snap = counters(cs.EMBEDDING)
    assert snap["collapsed"] + snap["peer_hit"] + snap["hit"] >= 9


def test_embedding_cache_off_without_redis_behaves_as_before(cfg, monkeypatch):
    monkeypatch.setattr(cfg, "redis_url", "", raising=False)
    calls = []
    monkeypatch.setattr(llm_client, "embed_texts", lambda texts: (calls.append(1), [[0.5, 0.0, 0.75]])[1])
    llm_client.embed_text("q")
    llm_client.embed_text("q")
    assert len(calls) == 1                                       # the process LRU still works
    assert cs.configured() is False and counters(cs.EMBEDDING)["bypass"] == 0


# ============================================================================== 3, 4, 5. retrieval + invalidation

@needs_redis
def test_retrieval_miss_then_identical_hit_without_touching_the_index(world):
    first = retrieve(world)
    assert first.cache_hit is False and world.vector.calls == 1
    second = retrieve(world)
    assert second.cache_hit is True and world.vector.calls == 1
    assert sig(second) == sig(first), "a cached ranking must reproduce the computed one exactly"
    assert second.stats["cache_final"] == "hit"
    assert "vector_search" not in second.timings and "cache_lookup" in second.timings
    assert second.stats["computed_timings_ms"], "the original compute timings are kept apart from this request's"
    assert counters(cs.RETRIEVAL_FINAL)["hit"] == 1


@needs_redis
def test_cached_retrieval_stores_ids_not_document_text(world, cfg):
    retrieve(world)
    raw = b"".join(_redis().get(k) for k in _keys(cfg) if b"retrieval" in k)
    assert b"alpha text" not in raw, "document text must not be stored by the retrieval cache"
    assert b"c1" in raw


@needs_redis
def test_stage_caches_serve_dense_and_sparse_when_only_the_final_key_changes(world):
    retrieve(world, top_k=4)
    assert world.vector.calls == 1
    other = retrieve(world, top_k=3)                           # different final key; same dense/sparse stage keys
    assert other.cache_hit is False
    assert world.vector.calls == 1, "the dense ranking should have come from the stage cache"
    assert counters(cs.RETRIEVAL_DENSE)["hit"] == 1 and counters(cs.RETRIEVAL_SPARSE)["hit"] == 1
    assert len(other.chunks) <= 3


@needs_redis
def test_collection_version_invalidation_on_upload(world):
    retrieve(world, top_k=5)
    retrieve(world, top_k=5)
    assert world.vector.calls == 1
    new = mk_chunk("c5", "d2", idx=2)
    world.vector.chunks.append(new)
    world.store.add_nodes([new])
    world.store.add_chunks_to_fts([new])
    fresh = retrieve(world, top_k=5)
    assert fresh.cache_hit is False and world.vector.calls == 2
    assert "c5" in {c.chunk_id for c in fresh.chunks}


@needs_redis
def test_document_delete_is_never_served_from_the_cache(world):
    warm = retrieve(world)
    assert "c3" in {c.chunk_id for c in warm.chunks}
    world.store.delete_document("d2")
    world.vector.delete_document("d2")
    after = retrieve(world)
    assert after.cache_hit is False
    assert not ({"c3", "c4"} & {c.chunk_id for c in after.chunks})


@needs_redis
def test_document_update_serves_the_new_text(world):
    before = retrieve(world)
    assert any(c.text == "alpha text of c1" for c in before.chunks)
    world.store.clear_document_content("d1")
    updated = [mk_chunk("c1", "d1", text="alpha REVISED text of c1"), mk_chunk("c2", "d1", text="alpha text of c2", idx=1)]
    world.store.add_nodes(updated)
    world.store.add_chunks_to_fts(updated)
    world.vector.chunks = [c for c in world.vector.chunks if c.document_id != "d1"] + updated
    after = retrieve(world)
    assert after.cache_hit is False
    assert any(c.text == "alpha REVISED text of c1" for c in after.chunks)


@needs_redis
def test_a_cached_ranking_whose_chunk_vanished_without_an_epoch_bump_is_a_miss(world):
    """Defence in depth: even if an invalidation were missed, the rebuild finds the chunk gone and recomputes."""
    retrieve(world)
    with world.store._lock_conn() as conn:                     # a raw delete: deliberately bypasses the epoch bump
        conn.execute("DELETE FROM document_nodes WHERE node_id = 'c1'")
        conn.execute("DELETE FROM chunks_fts WHERE chunk_id = 'c1'")
    world.vector.chunks = [c for c in world.vector.chunks if c.chunk_id != "c1"]
    after = retrieve(world)
    assert after.cache_hit is False and "c1" not in {c.chunk_id for c in after.chunks}
    assert counters(cs.RETRIEVAL_FINAL)["stale"] >= 1


@needs_redis
def test_epochs_move_on_every_content_and_access_mutation(world):
    scope = cv.collection_scope(COLL)
    read = lambda s: world.store.cache_versions([s])[s]       # noqa: E731
    v0 = read(scope)
    world.store.add_nodes([mk_chunk("c9", "d1", idx=9)])
    assert read(scope) == v0 + 1
    world.store.add_chunks_to_fts([mk_chunk("c9", "d1", idx=9)])
    assert read(scope) == v0 + 2
    world.store.update_document_status("d1", DocumentStatus.READY)
    assert read(scope) == v0 + 3
    world.store.clear_document_content("d1")
    assert read(scope) == v0 + 4
    world.store.delete_document("d1")
    assert read(scope) == v0 + 5
    acl = cv.acl_scope("default")
    a0 = read(acl)
    world.store.grant_collection_access(COLL, "user", "u1", "viewer")
    world.store.revoke_collection_access(COLL, "user", "u1")
    world.store.grant_document_access("d2", COLL, "user", "u1", "document:read")
    world.store.revoke_document_access("d2", "user", "u1")
    world.store.set_collection_ownership(COLL, visibility="private")
    assert read(acl) == a0 + 5
    world.store.delete_collection(COLL)
    assert read(scope) == v0 + 6


# ============================================================================== 6, 7. tenants and access

@needs_redis
def test_tenants_never_share_a_retrieval_entry(world):
    a = AccessScope(tenant_id="tenant-a", collection_id=COLL, allowed_document_ids=None)
    b = AccessScope(tenant_id="tenant-b", collection_id=COLL, allowed_document_ids=None)
    retrieve(world, access=a)
    assert world.vector.calls == 1
    other = retrieve(world, access=b)
    assert other.cache_hit is False and world.vector.calls == 2
    assert retrieve(world, access=a).cache_hit is True and retrieve(world, access=b).cache_hit is True
    assert world.vector.calls == 2


@needs_redis
def test_different_document_scopes_never_share_and_a_hit_is_still_confined(world):
    only_d1 = AccessScope(tenant_id="t", collection_id=COLL, allowed_document_ids=frozenset({"d1"}))
    only_d2 = AccessScope(tenant_id="t", collection_id=COLL, allowed_document_ids=frozenset({"d2"}))
    r1 = retrieve(world, access=only_d1)
    r2 = retrieve(world, access=only_d2)
    assert {c.document_id for c in r1.chunks} == {"d1"} and {c.document_id for c in r2.chunks} == {"d2"}
    again = retrieve(world, access=only_d1)
    assert again.cache_hit is True and {c.document_id for c in again.chunks} == {"d1"}


@needs_redis
def test_a_tampered_entry_cannot_widen_the_callers_scope(world, cfg):
    """If an entry holding d2 chunks were ever read under a d1-only key, the rebuild's scope check refuses it."""
    only_d1 = AccessScope(tenant_id="t", collection_id=COLL, allowed_document_ids=frozenset({"d1"}))
    everyone = retrieve(world)
    ctx = rrc.build_context(world.service, "alpha", COLL, 4, RetrievalStrategy.HYBRID_RRF, None, None,
                            only_d1.allowed_document_ids, only_d1, None, None)
    data, _ = world.service._final_encode(everyone)             # the unrestricted ranking: includes d2 chunks
    cs.get_cache().put(cs.RETRIEVAL_FINAL, ctx.final_key, data, {})
    before = world.vector.calls
    result = retrieve(world, access=only_d1)
    assert result.cache_hit is False and {c.document_id for c in result.chunks} == {"d1"}
    assert world.vector.calls > before


@needs_redis
def test_acl_change_makes_old_entries_unreachable(world):
    scope = AccessScope(tenant_id="default", collection_id=COLL, allowed_document_ids=frozenset({"d1", "d2"}))
    retrieve(world, access=scope)
    assert retrieve(world, access=scope).cache_hit is True
    world.store.grant_document_access("d2", COLL, "user", "someone", "document:read")      # an access change
    assert retrieve(world, access=scope).cache_hit is False


@needs_redis
def test_user_role_change_endpoint_moves_the_access_epoch(world, monkeypatch):
    monkeypatch.setattr(metadata_store_module, "_store", world.store)
    before = world.store.cache_versions([cv.acl_scope("acme")])[cv.acl_scope("acme")]
    cv.bump_access_if_open("acme", "role change")
    assert world.store.cache_versions([cv.acl_scope("acme")])[cv.acl_scope("acme")] == before + 1


# ============================================================================== 8. rerank cache

def _cands(*texts, scope="s1"):
    return [RetrievedChunk(chunk_id=f"r{i}", document_id="d1", collection_id=COLL, page_number=1, text=t,
                           score=0.5 - i * 0.01, retrieved_via="dense", cache_scope=scope) for i, t in enumerate(texts)]


class CountingScorer:
    def __init__(self, scores=None):
        self.calls = 0
        self.scores = scores
        self.error: Exception | None = None
        self.delay = 0.0
        self._lock = threading.Lock()

    def __call__(self, query, chunks):
        with self._lock:
            self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            raise self.error
        return self.scores if self.scores is not None else [0.1 * (i + 1) for i in range(len(chunks))]


@needs_redis
def test_rerank_hit_replays_the_exact_candidate_to_score_mapping(cfg):
    scorer = CountingScorer([0.2, 0.9, 0.5])
    rr = LLMReranker(score_fn=scorer, settings=cfg)
    first = rr.rerank("q", _cands("a", "b", "c"))
    assert [c.chunk_id for c in first] == ["r1", "r2", "r0"] and scorer.calls == 1
    second = rr.rerank("q", _cands("a", "b", "c"))
    assert scorer.calls == 1 and rr.last_stats.cache_hit and rr.last_stats.cache_source == "hit"
    assert [(c.chunk_id, c.score, c.relevance) for c in second] == [(c.chunk_id, c.score, c.relevance) for c in first]
    assert rr.last_stats.status == "cached" and rr.last_stats.model_calls == 0


@needs_redis
def test_rerank_key_covers_candidate_text_query_scope_and_order(cfg):
    scorer = CountingScorer()
    rr = LLMReranker(score_fn=scorer, settings=cfg)
    rr.rerank("q", _cands("a", "b"))
    rr.rerank("q", _cands("a", "b CHANGED"))            # same ids, edited text
    rr.rerank("another question", _cands("a", "b"))
    rr.rerank("q", _cands("a", "b", scope="other-tenant"))
    rr.rerank("q", list(reversed(_cands("a", "b"))))    # same candidates, different presentation order
    assert scorer.calls == 5, "each of these is a different input to the scorer"
    rr.rerank("q", _cands("a", "b"))
    assert scorer.calls == 5


@needs_redis
def test_failed_wrong_count_and_timed_out_rerank_results_are_not_cached(cfg):
    scorer = CountingScorer()
    rr = LLMReranker(score_fn=scorer, settings=cfg)
    scorer.error = RuntimeError("scorer exploded")
    out = rr.rerank("q", _cands("a", "b"))
    assert [c.chunk_id for c in out] == ["r0", "r1"] and rr.last_stats.status == "degraded"
    scorer.error = None
    scorer.scores = [0.5]                                  # one score for two candidates
    rr.rerank("q", _cands("a", "b"))
    assert rr.last_stats.status == "degraded"
    assert _keys(cfg, cs.RERANK) == []
    scorer.scores = None
    rr.rerank("q", _cands("a", "b"))
    assert rr.last_stats.status == "ok" and scorer.calls == 3 and len(_keys(cfg, cs.RERANK)) == 1


@needs_redis
def test_a_timed_out_rerank_does_not_write_when_it_finishes_late(cfg, monkeypatch):
    monkeypatch.setattr(cfg, "rerank_timeout_ms", 150, raising=False)
    scorer = CountingScorer()
    scorer.delay = 1.5                                     # well past the deadline PLUS the reranker's 0.5 s grace
    rr = LLMReranker(score_fn=scorer, settings=cfg)
    out = rr.rerank("q", _cands("a", "b"))
    assert rr.last_stats.status == "degraded" and [c.chunk_id for c in out] == ["r0", "r1"]
    time.sleep(1.6)                                        # let the abandoned worker finish
    assert _keys(cfg, cs.RERANK) == [], "an abandoned worker's late result must not be stored"


@needs_redis
def test_concurrent_identical_rerank_requests_score_once(cfg):
    scorer = CountingScorer()
    scorer.delay = 0.4
    rr = LLMReranker(score_fn=scorer, settings=cfg)
    results = []
    threads = [threading.Thread(target=lambda: results.append([c.chunk_id for c in rr.rerank("q", _cands("a", "b", "c"))]))
               for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert scorer.calls == 1 and len(results) == 8 and all(r == results[0] for r in results)


# ============================================================================== 9, 10. concurrency

@needs_redis
def test_concurrent_identical_retrievals_search_the_index_once(world):
    world.vector.delay = 0.4
    out = []
    threads = [threading.Thread(target=lambda: out.append(sig(retrieve(world)))) for _ in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert world.vector.calls == 1 and len(out) == 10 and all(o == out[0] for o in out)


@needs_redis
def test_stampede_on_one_key_computes_once_even_across_simulated_workers(cfg):
    """Two 'workers' (independent flight tables) race for one key; the Redis lease makes the second wait for the first."""
    cache = cs.get_cache()
    key = cache.make_key(cs.RERANK, "stampede")
    computed = []
    other_flights = cs.CacheService()                       # a second worker: its own in-process flight table
    results = []

    def worker(svc):
        def compute():
            computed.append(1)
            time.sleep(0.5)
            return [1, 2, 3]

        value, source = svc.get_or_compute(cs.RERANK, key, compute, encode=lambda v: (v, {}), decode=lambda d, m: d)
        results.append((value, source))

    threads = [threading.Thread(target=worker, args=(cache,)), threading.Thread(target=worker, args=(other_flights,))]
    threads[0].start()
    time.sleep(0.1)
    threads[1].start()
    [t.join() for t in threads]
    assert len(computed) == 1, results
    assert sorted(s for _, s in results) == ["miss", "peer"]
    assert all(v == [1, 2, 3] for v, _ in results)


@needs_redis
def test_a_follower_gives_up_waiting_and_computes_itself_when_the_leader_never_finishes(cfg):
    cache = cs.get_cache()
    key = cache.make_key(cs.RERANK, "dead-leader")
    _redis().set(key + ":lk", "someone-else", px=20_000)      # a lease held by a worker that died
    started = time.perf_counter()
    value, source = cache.get_or_compute(cs.RERANK, key, lambda: "mine", encode=lambda v: (v, {}), decode=lambda d, m: d,
                                         wait_s=0.3)
    assert value == "mine" and source == "miss" and time.perf_counter() - started < 3
    assert counters(cs.RERANK)["lease_timeout"] == 1


# ============================================================================== 11, 12. outage and timeout

def test_redis_down_runs_the_original_operation_and_never_raises(cfg, monkeypatch):
    monkeypatch.setattr(cfg, "redis_url", "redis://127.0.0.1:6399/0", raising=False)
    cs.get_cache().reset_for_tests()
    calls = []
    started = time.perf_counter()
    value, source = cs.get_cache().get_or_compute(
        cs.EMBEDDING, "k", lambda: (calls.append(1), "computed")[1], encode=lambda v: (v, {}), decode=lambda d, m: d)
    assert value == "computed" and source == "miss" and calls == [1]
    assert time.perf_counter() - started < 3
    again = time.perf_counter()
    cs.get_cache().get_or_compute(cs.EMBEDDING, "k", lambda: "again", encode=lambda v: (v, {}), decode=lambda d, m: d)
    assert time.perf_counter() - again < 0.2, "the breaker should skip Redis during the cooldown"
    snap = counters(cs.EMBEDDING)
    assert snap["error"] >= 1 and snap["bypass"] >= 1


def test_redis_down_does_not_change_retrieval_results(world, cfg, monkeypatch):
    baseline = retrieve(world)
    monkeypatch.setattr(cfg, "redis_url", "redis://127.0.0.1:6399/0", raising=False)
    cs.get_cache().reset_for_tests()
    degraded = retrieve(world)
    assert sig(degraded) == sig(baseline) and degraded.cache_hit is False
    assert cs.configured() and not cs.get_cache().available()


def test_a_stalled_redis_costs_one_socket_timeout_then_a_cooldown(cfg, monkeypatch):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(8)                                           # accepts connections, never answers
    port = server.getsockname()[1]
    try:
        monkeypatch.setattr(cfg, "redis_url", f"redis://127.0.0.1:{port}/0", raising=False)
        monkeypatch.setattr(cfg, "cache_redis_socket_timeout_ms", 300, raising=False)
        cs.get_cache().reset_for_tests()
        started = time.perf_counter()
        value, _src = cs.get_cache().get_or_compute(cs.RERANK, "k", lambda: "ok", encode=lambda v: (v, {}), decode=lambda d, m: d)
        assert value == "ok" and time.perf_counter() - started < 2.5
        quick = time.perf_counter()
        cs.get_cache().get_or_compute(cs.RERANK, "k", lambda: "ok", encode=lambda v: (v, {}), decode=lambda d, m: d)
        assert time.perf_counter() - quick < 0.2
        assert counters(cs.RERANK)["error"] >= 1
    finally:
        server.close()


# ============================================================================== 13, 14. malformed and expired entries

@needs_redis
def test_malformed_and_foreign_entries_are_misses_and_self_heal(cfg):
    cache = cs.get_cache()
    key = cache.make_key(cs.RERANK, "mal")
    good = lambda: cache.get_or_compute(cs.RERANK, key, lambda: [7], encode=lambda v: (v, {}), decode=lambda d, m: d)  # noqa: E731
    for garbage in (b"not json {{{", b'{"v":999,"c":"rerank","d":[1]}', b'{"v":1,"c":"embedding","d":[1]}', b"[]", b'{"v":1,"c":"rerank"}'):
        _redis().set(key, garbage, ex=60)
        value, source = good()
        assert value == [7] and source == "miss"
        assert _redis().get(key) != garbage, "the bad entry should have been replaced"
        _redis().delete(key)
    assert counters(cs.RERANK)["malformed"] == 5


@needs_redis
def test_expired_entries_are_misses(cfg):
    cache = cs.get_cache()
    key = cache.make_key(cs.RERANK, "ttl")
    assert cache.put(cs.RERANK, key, [1], {}, ttl=1)
    assert cache.get(cs.RERANK, key) is not None
    time.sleep(1.3)
    assert cache.get(cs.RERANK, key) is None


@needs_redis
def test_ttl_has_jitter_and_oversized_values_are_not_stored(cfg, monkeypatch):
    monkeypatch.setattr(cfg, "cache_ttl_jitter", 0.2, raising=False)
    ttls = {cs.category_ttl(cs.RERANK) for _ in range(20)}
    assert len(ttls) > 1 and all(1800 * 0.8 - 1 <= t <= 1800 * 1.2 + 1 for t in ttls)
    monkeypatch.setattr(cfg, "cache_max_value_bytes", 2048, raising=False)
    key = cs.get_cache().make_key(cs.RERANK, "big")
    assert cs.get_cache().put(cs.RERANK, key, ["x" * 5000], {}) is False
    assert _redis().exists(key) == 0 and counters(cs.RERANK)["write_skipped"] == 1


# ============================================================================== 15. degraded results

@needs_redis
def test_degraded_retrieval_is_returned_but_never_stored_as_a_final_ranking(world, cfg):
    world.vector.error = RuntimeError("index unavailable")
    degraded = retrieve(world)
    assert degraded.fallbacks and degraded.cache_hit is False
    assert _keys(cfg, cs.RETRIEVAL_FINAL) == [] and _keys(cfg, cs.RETRIEVAL_DENSE) == []
    world.vector.error = None
    healthy = retrieve(world)
    assert not healthy.fallbacks and len(_keys(cfg, cs.RETRIEVAL_FINAL)) == 1
    assert retrieve(world).cache_hit is True


@needs_redis
def test_a_timed_out_source_is_not_stored_even_when_it_finishes_later(world, cfg, monkeypatch):
    monkeypatch.setattr(cfg, "vector_search_timeout_ms", 150, raising=False)
    world.vector.delay = 0.6
    result = retrieve(world)
    assert "vector_timeout" in result.fallbacks
    time.sleep(0.9)
    assert _keys(cfg, cs.RETRIEVAL_FINAL) == [] and _keys(cfg, cs.RETRIEVAL_DENSE) == []


# ============================================================================== 16, 18. answer cache

def _answer_state(**override):
    chunks = [
        RetrievedChunk(chunk_id="c1", document_id="d1", collection_id=COLL, page_number=1, text="alpha one", score=0.9,
                       relevance=0.9, document_name="d1.txt"),
        RetrievedChunk(chunk_id="c2", document_id="d2", collection_id=COLL, page_number=2, text="alpha two", score=0.8,
                       relevance=0.8, document_name="d2.txt"),
    ]
    evidence = [
        EvidenceItem(evidence_id=f"E{i + 1}", chunk_id=c.chunk_id, document_id=c.document_id, page_number=c.page_number,
                     document_name=c.document_name, content=c.text) for i, c in enumerate(chunks)
    ]
    access = AccessScope(tenant_id="t1", collection_id=COLL, user_id="u1", role=Role.USER, allowed_document_ids=None,
                         permissions=frozenset({Permission.KNOWLEDGE_BASE_READ}))
    state = {
        "query": "What is alpha?", "collection_id": COLL, "document_id": None, "answer_style": "auto", "access": access,
        "chunks": chunks, "evidence": evidence, "grounded_pipeline_enabled": True, "rerank_enabled": True,
        "retrieval_fallbacks": [], "retrieval_exhausted": False,
        "grounding": GroundingInfo(verified=True, verdict="pass", grounding_status="grounded", claim_count=1,
                                   supported_claim_count=1, evidence=evidence),
        "mcp_decision": MCPDecisionResult(allow=True, reason="ok", thresholds_applied={}),
        "sources": [SourceAttribution(document_id="d1", page_number=1, chunk_id="c1", snippet="alpha one")],
        "blocked": False, "latency": {"generation_ms": 900.0},
    }
    state.update(override)
    return state


@pytest.fixture
def answers(cfg, world, monkeypatch):
    monkeypatch.setattr(cfg, "answer_cache_enabled", True, raising=False)
    monkeypatch.setattr(answer_cache, "_gate_label", lambda tenant: "platform:v1")
    return answer_cache.AnswerCache(store=world.store)


def test_answer_cache_is_disabled_by_default():
    assert get_settings().answer_cache_enabled is False
    assert answer_cache.enabled() is False


@needs_redis
def test_answer_round_trip_and_the_evidence_is_not_stored(answers, cfg):
    state = _answer_state()
    assert answers.store_answer(state, "alpha is one [E1].") is True
    hit = answers.lookup(_answer_state())
    assert hit is not None and hit.answer == "alpha is one [E1]." and hit.grounding.verified
    assert hit.grounding.evidence == [], "stored grounding carries no evidence text; the node re-attaches the current one"
    raw = b"".join(_redis().get(k) for k in _keys(cfg, cs.ANSWER))
    assert b"alpha two" not in raw


@needs_redis
@pytest.mark.parametrize("override,reason", [
    ({"grounded_pipeline_enabled": False}, "grounded_pipeline_off"),
    ({"grounding": None}, "no_grounding"),
    ({"grounding": GroundingInfo(verified=False, verdict="pass", grounding_status="grounded")}, "not_verified"),
    ({"grounding": GroundingInfo(verified=True, verdict="partial", grounding_status="grounded")}, "verdict"),
    ({"grounding": GroundingInfo(verified=True, verdict="pass", grounding_status="partially_grounded")}, "not_grounded"),
    ({"grounding": GroundingInfo(verified=True, verdict="pass", grounding_status="grounded", unverified_claims=["x"])}, "unverified_claims"),
    ({"grounding": GroundingInfo(verified=True, verdict="pass", grounding_status="grounded", failure_reason="insufficient_evidence")}, "failure_reason"),
    ({"mcp_decision": MCPDecisionResult(allow=False, reason="blocked", thresholds_applied={})}, "gate_not_allowed"),
    ({"mcp_decision": None}, "gate_not_allowed"),
    ({"blocked": True}, "blocked"),
    ({"sources": []}, "no_sources"),
    ({"retrieval_fallbacks": ["bm25_timeout"]}, "retrieval_degraded"),
    ({"retrieval_exhausted": True}, "retrieval_exhausted"),
    ({"no_answer_reason": "insufficient"}, "refusal_or_fallback"),
    ({"access": None}, "no_identified_scope"),
    ({"answer_cache_hit": True}, "answer_cache_hit"),
    ({"sources": [SourceAttribution(document_id="d1", page_number=1, chunk_id="not-in-evidence", snippet="x")]}, "source_not_in_evidence"),
])
def test_answer_ineligible_states_are_never_stored(answers, cfg, override, reason):
    ok, why = answers.eligibility(_answer_state(**override), "a real answer [E1].")
    assert (ok, why) == (False, reason)
    assert answers.store_answer(_answer_state(**override), "a real answer [E1].") is False
    assert _keys(cfg, cs.ANSWER) == []


@needs_redis
def test_refusals_empty_and_unscored_answers_are_never_stored(answers, cfg):
    from app.services.mcp.mcp_service import FALLBACK_MESSAGE

    assert answers.eligibility(_answer_state(), FALLBACK_MESSAGE) == (False, "refusal_or_fallback")
    assert answers.eligibility(_answer_state(), "   ") == (False, "empty_answer")
    unscored = _answer_state()
    for c in unscored["chunks"]:
        c.relevance = None
    assert answers.eligibility(unscored, "answer [E1].") == (False, "rerank_unscored")
    assert answers.eligibility(_answer_state(access=AccessScope(
        tenant_id="t1", collection_id=COLL, user_id="u1", allowed_document_ids=frozenset({"d2"}))), "a [E1].") == \
        (False, "source_outside_scope")


@needs_redis
def test_answer_hit_requires_the_same_evidence_fingerprint(answers):
    answers.store_answer(_answer_state(), "alpha is one [E1].")
    changed = _answer_state()
    changed["chunks"][0].text = "alpha one, EDITED"
    changed["evidence"][0] = changed["evidence"][0].model_copy(update={"content": "alpha one, EDITED"})
    assert answers.lookup(changed) is None, "the evidence the answer was built from changed"
    reordered = _answer_state()
    reordered["evidence"] = list(reversed(reordered["evidence"]))
    assert answers.lookup(reordered) is None
    assert answers.lookup(_answer_state()) is not None


@needs_redis
def test_answers_never_leak_across_users_tenants_roles_or_scopes(answers):
    answers.store_answer(_answer_state(), "alpha is one [E1].")

    def access(**kw):
        base = dict(tenant_id="t1", collection_id=COLL, user_id="u1", role=Role.USER, allowed_document_ids=None,
                    permissions=frozenset({Permission.KNOWLEDGE_BASE_READ}))
        base.update(kw)
        return AccessScope(**base)

    assert answers.lookup(_answer_state(access=access())) is not None
    assert answers.lookup(_answer_state(access=access(user_id="u2"))) is None, "another user"
    assert answers.lookup(_answer_state(access=access(tenant_id="t2"))) is None, "another tenant"
    assert answers.lookup(_answer_state(access=access(role=Role.MANAGER))) is None, "another role"
    assert answers.lookup(_answer_state(access=access(permissions=frozenset(Permission)))) is None, "another permission set"
    assert answers.lookup(_answer_state(access=access(allowed_document_ids=frozenset({"d1", "d2"})))) is None, "another document scope"
    assert answers.lookup(_answer_state(query="what is alpha?")) is None, "the exact query, case included"
    assert answers.lookup(_answer_state(answer_style="brief")) is None


@needs_redis
def test_answer_hit_respects_epochs_gate_prompt_and_model_changes(answers, world, monkeypatch):
    answers.store_answer(_answer_state(), "alpha is one [E1].")
    assert answers.lookup(_answer_state()) is not None
    monkeypatch.setattr(answer_cache, "_gate_label", lambda tenant: "platform:v2|tenant:t1:v1")
    assert answers.lookup(_answer_state()) is None, "the quality-gate thresholds changed"
    monkeypatch.setattr(answer_cache, "_gate_label", lambda tenant: "platform:v1")
    assert answers.lookup(_answer_state()) is not None
    world.store.grant_collection_access(COLL, "user", "x", "viewer")           # access epoch of the default tenant...
    assert answers.lookup(_answer_state()) is not None                         # ...is not tenant t1's
    cv.bump_access(world.store, "t1", "grant")
    assert answers.lookup(_answer_state()) is None, "an access change in the tenant"
    answers.store_answer(_answer_state(), "alpha is one [E1].")
    world.store.add_nodes([mk_chunk("zz", "d1", idx=50)])                       # collection content changed
    assert answers.lookup(_answer_state()) is None
    answers.store_answer(_answer_state(), "alpha is one [E1].")
    assert answers.lookup(_answer_state()) is not None
    monkeypatch.setattr(get_settings(), "generation_prompt_version", "v-next", raising=False)
    assert answers.lookup(_answer_state()) is None, "a prompt version change"
    monkeypatch.setattr(get_settings(), "generation_prompt_version", "v2", raising=False)
    monkeypatch.setattr(get_settings(), "llm_model", "another-model", raising=False)
    assert answers.lookup(_answer_state()) is None, "a different model"


@needs_redis
def test_answer_hit_re_validates_a_poisoned_entry(answers, cfg):
    state = _answer_state()
    answers.store_answer(state, "alpha is one [E1].")
    (key,) = _keys(cfg, cs.ANSWER)
    entry = json.loads(_redis().get(key))

    def put(mutate):
        copy = json.loads(json.dumps(entry))
        mutate(copy["d"])
        _redis().set(key, json.dumps(copy).encode(), ex=60)
        return answers.lookup(_answer_state())

    assert put(lambda d: None) is not None
    assert put(lambda d: d["binding"].update(user="someone-else")) is None, "embedded binding must match the live request"
    assert put(lambda d: d["grounding"].update(verified=False)) is None
    assert put(lambda d: d["grounding"].update(verdict="abstain")) is None
    assert put(lambda d: d.update(answer="")) is None
    assert put(lambda d: d["sources"][0].update(chunk_id="from-another-request")) is None
    assert put(lambda d: d["sources"].clear()) is None
    assert put(lambda d: d.update(sources="garbage")) is None


@needs_redis
def test_answer_hit_refuses_a_citation_outside_the_callers_document_scope(answers):
    answers.store_answer(_answer_state(), "alpha is one [E1].")
    # same binding is impossible with a different scope, so craft the check directly against the validator
    binding = answers.binding(_answer_state())
    data = {"binding": binding, "answer": "x", "sources": [SourceAttribution(document_id="d1", page_number=1, chunk_id="c1", snippet="s").model_dump(mode="json")],
            "grounding": GroundingInfo(verified=True, verdict="pass", grounding_status="grounded").model_dump(mode="json")}
    assert answer_cache.AnswerCache._validate(data, binding, {"c1"}, None) is not None
    assert answer_cache.AnswerCache._validate(data, binding, {"c1"}, frozenset({"d2"})) is None


@needs_redis
def test_answer_cache_needs_an_identified_scope_and_evidence(answers):
    assert answers.binding(_answer_state(access=None)) is None
    assert answers.binding(_answer_state(evidence=[])) is None
    assert answers.lookup(_answer_state(access=None)) is None


# ============================================================================== 17. multi-worker consistency

@needs_redis
def test_two_workers_sharing_redis_and_sqlite_see_each_others_entries_and_invalidations(world, cfg, tmp_path):
    """Worker B is a second MetadataStore + RetrievalService on the same SQLite file and the same Redis."""
    vector_b = FakeVector(world.vector.chunks)
    store_b = MetadataStore(str(tmp_path / "meta.db"))
    service_b = RetrievalService(vector_b, store_b, cfg)

    def run_b():
        return service_b.retrieve_multimodal(query="alpha", collection_id=COLL, top_k=4, strategy=RetrievalStrategy.HYBRID_RRF)

    warm = retrieve(world)                                     # worker A computes and stores
    seen_by_b = run_b()
    assert seen_by_b.cache_hit is True and vector_b.calls == 0 and sig(seen_by_b) == sig(warm)
    world.store.delete_document("d2")                          # worker A deletes a document...
    world.vector.delete_document("d2")
    vector_b.delete_document("d2")
    after_b = run_b()                                          # ...worker B must not serve the old ranking
    assert after_b.cache_hit is False
    assert not ({"c3", "c4"} & {c.chunk_id for c in after_b.chunks})


@needs_redis
def test_a_separate_process_hits_the_entry_this_process_wrote_and_sees_invalidation(world, cfg, tmp_path):
    retrieve(world)                                            # this process = worker A
    env = {**os.environ, "PYTHONPATH": str(BACKEND), "MW_DB": str(tmp_path / "meta.db"), "MW_PREFIX": cfg.redis_key_prefix,
           "MW_REDIS": REDIS_URL, "PYTHONIOENCODING": "utf-8"}
    code = "import sys; sys.path.insert(0, 'tests'); import test_redis_cache as t; t.worker_main()"

    def run_worker():
        out = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=180)
        assert out.returncode == 0, out.stderr[-1500:]
        return json.loads(out.stdout.strip().splitlines()[-1])

    first = run_worker()
    assert first["cache_hit"] is True and first["vector_calls"] == 0, first
    world.store.delete_document("d2")
    second = run_worker()
    assert second["cache_hit"] is False and second["vector_calls"] >= 1, second


def worker_main() -> None:
    """Entry point of the second 'worker' process in the test above (also importable as a script)."""
    from app.core.config import get_settings as gs

    s = gs()
    for name, value in {**_BASE_SETTINGS, "redis_url": os.environ["MW_REDIS"], "redis_key_prefix": os.environ["MW_PREFIX"]}.items():
        setattr(s, name, value)
    import app.services.retrieval.retrieval_service as rs

    rs.embed_text = lambda q: [0.1, 0.2, 0.3]
    store = MetadataStore(os.environ["MW_DB"])
    chunks = [c for c in (mk_chunk("c1", "d1"), mk_chunk("c2", "d1", idx=1), mk_chunk("c3", "d2"), mk_chunk("c4", "d2", idx=1))
              if store.get_nodes([c.chunk_id])]
    vector = FakeVector(chunks)
    result = RetrievalService(vector, store, s).retrieve_multimodal(
        query="alpha", collection_id=COLL, top_k=4, strategy=RetrievalStrategy.HYBRID_RRF)
    print(json.dumps({"cache_hit": result.cache_hit, "vector_calls": vector.calls, "ids": [c.chunk_id for c in result.chunks]}))


# ============================================================================== misc: legacy tier, async, diagnostics

def test_legacy_in_process_cache_is_untouched_without_redis_and_does_not_alias_the_first_caller(world, cfg, monkeypatch):
    from app.services.retrieval.retrieval_cache import reset_caches

    monkeypatch.setattr(cfg, "redis_url", "", raising=False)
    reset_caches()
    first = retrieve(world)
    scores_before = [c.score for c in first.chunks]
    for c in first.chunks:                                      # what the reranker does to the objects it is handed
        c.score = 0.0
    second = retrieve(world)
    assert second.cache_hit is True and [c.score for c in second.chunks] == scores_before
    assert cs.configured() is False


@needs_redis
def test_async_api_hits_collapses_and_fails_open(cfg):
    async def scenario():
        cache = cs.get_cache()
        key = cache.make_key(cs.RERANK, "async")
        computed = []

        async def compute():
            computed.append(1)
            await asyncio.sleep(0.2)
            return [4, 5]

        enc, dec = (lambda v: (v, {})), (lambda d, m: d)
        results = await asyncio.gather(*[cache.aget_or_compute(cs.RERANK, key, compute, encode=enc, decode=dec) for _ in range(6)])
        assert len(computed) == 1 and {tuple(v) for v, _ in results} == {(4, 5)}
        value, source = await cache.aget_or_compute(cs.RERANK, key, compute, encode=enc, decode=dec)
        assert source == "hit" and value == [4, 5] and len(computed) == 1

    asyncio.run(scenario())


@needs_redis
def test_the_sync_api_never_blocks_the_event_loop(cfg):
    async def scenario():
        cache = cs.get_cache()
        key = cache.make_key(cs.RERANK, "on-loop")
        assert cache.get(cs.RERANK, key) is None                      # skipped, not a blocking Redis call
        assert cache.put(cs.RERANK, key, [1], {}) is False
        value, _src = cache.get_or_compute(cs.RERANK, key, lambda: "ran", encode=lambda v: (v, {}), decode=lambda d, m: d)
        assert value == "ran"                                          # still correct: it just ran uncached
        assert await cache.aput(cs.RERANK, key, [1], {}) is True       # the async API works on the loop

    asyncio.run(scenario())
    assert counters(cs.RERANK)["bypass"] >= 2


def test_async_api_fails_open_when_redis_is_down(cfg, monkeypatch):
    monkeypatch.setattr(cfg, "redis_url", "redis://127.0.0.1:6399/0", raising=False)
    cs.get_cache().reset_for_tests()

    async def scenario():
        async def compute():
            return "computed"

        return await cs.get_cache().aget_or_compute(cs.RERANK, "k", compute, encode=lambda v: (v, {}), decode=lambda d, m: d)

    value, _source = asyncio.run(scenario())
    assert value == "computed"


@needs_redis
def test_diagnostics_snapshot_reports_the_tier_and_estimates_avoided_work(world, cfg):
    from app.diagnostics.caches import process_snapshot

    retrieve(world)
    retrieve(world)
    snap = process_snapshot()
    names = {layer["name"] for layer in snap["layers"]}
    assert "redis_cache:retrieval_final" in names
    tier = snap["cache_tier"]
    assert tier["configured"] is True and tier["categories"]["retrieval_final"]["hit"] == 1
    assert tier["redis"]["maxmemory_policy"] is not None and "evicted_keys" in tier["redis"]
    assert tier["categories"]["retrieval_final"]["est_time_saved_ms"] >= 0
    assert "estimates" in " ".join(tier["notes"])


@needs_redis
def test_nothing_sensitive_is_logged_for_a_cache_failure(cfg, monkeypatch, caplog):
    import logging

    monkeypatch.setattr(cfg, "redis_url", "redis://:s3cretpass@127.0.0.1:6399/0", raising=False)
    cs.get_cache().reset_for_tests()
    with caplog.at_level(logging.DEBUG):
        cs.get_cache().get_or_compute(cs.EMBEDDING, "key-with-a-sensitive-looking-name", lambda: "v",
                                      encode=lambda v: (v, {}), decode=lambda d, m: d)
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "s3cretpass" not in text and "key-with-a-sensitive-looking-name" not in text
