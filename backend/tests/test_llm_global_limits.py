"""Cross-worker limits, tenant fairness, and the rerank lifecycle vocabulary.

Two `LLMGovernor` instances that share one Redis stand in for two uvicorn workers: their in-process
counters are independent, so anything they agree on can only have come through Redis. The tests that need
Redis skip when none is reachable (the compose Redis on 6380 is used, with a random key prefix per test).
"""
from __future__ import annotations

import threading
import time
import uuid
from types import SimpleNamespace

import pytest

from app.core import redis_client
from app.core.llm_global_slots import get_global_slots
from app.core.llm_governor import (
    CancelToken,
    LLMCancelled,
    LLMDeadlineExceeded,
    LLMGovernor,
    LLMOverloaded,
    deadline_scope,
    get_governor,
)
from app.core.llm_ledger import get_ledger, llm_scope
from app.models.schemas import NodeType, RetrievedChunk
from app.services.reranking.reranker_service import LLMReranker, RerankStats

REDIS_URL = "redis://127.0.0.1:6380/15"


def _reachable() -> bool:
    try:
        import redis

        redis.Redis.from_url(REDIS_URL, socket_connect_timeout=0.5).ping()
        return True
    except Exception:  # noqa: BLE001
        return False


needs_redis = pytest.mark.skipif(not _reachable(), reason=f"no Redis at {REDIS_URL}")


def _settings(**over):
    base = dict(
        llm_governor_enabled=True, llm_provider_max_concurrency=4, llm_interactive_reserve=2,
        llm_purpose_limits={}, llm_purpose_queue_max=4, llm_breaker_threshold=5, llm_breaker_cooldown_s=1.0,
        llm_tenant_max_share=1.0, llm_global_limits="auto", llm_global_wait_s=2.0, llm_max_lease_s=150.0,
        redis_url=REDIS_URL, redis_key_prefix="x:", redis_cache_ttl_seconds=60, redis_finished_job_ttl_seconds=30,
    )
    base.update(over)
    return SimpleNamespace(**base)


@pytest.fixture
def shared(monkeypatch):
    """Redis wired in under a private key prefix; yields a factory for 'workers' (governors)."""
    prefix = f"t{uuid.uuid4().hex[:8]}:"
    base = _settings(redis_key_prefix=prefix)
    for target in ("app.core.redis_client.get_settings", "app.core.config.get_settings"):
        monkeypatch.setattr(target, lambda: base)
    redis_client.reset_for_tests()
    client = redis_client.get_redis()

    def worker(**over):
        return LLMGovernor(_settings(redis_key_prefix=prefix, **over))

    yield worker
    for k in client.scan_iter(match=prefix + "*"):
        client.delete(k)
    redis_client.reset_for_tests()


@needs_redis
def test_the_provider_budget_is_shared_between_workers(shared):
    a, b = shared(llm_provider_max_concurrency=2), shared(llm_provider_max_concurrency=2)
    held = [a.acquire("generation"), a.acquire("generation")]       # worker A uses the whole budget
    t0 = time.monotonic()
    with pytest.raises((LLMOverloaded, LLMDeadlineExceeded)):
        with deadline_scope(0.4):
            b.acquire("generation")                                    # locally B is idle, but Redis says full
    assert time.monotonic() - t0 < 1.5
    held[0].finish()
    with deadline_scope(2.0):
        again = b.acquire("generation")                                # a slot freed on A is usable on B
    again.finish()
    held[1].finish()


@needs_redis
def test_a_crashed_workers_lease_expires_but_a_live_workers_lease_does_not(shared):
    a = shared(llm_provider_max_concurrency=1, llm_lease_ttl_s=1.0)
    b = shared(llm_provider_max_concurrency=1, llm_lease_ttl_s=1.0)
    slot = a.acquire("generation")
    # a LIVE worker keeps renewing: well past one ttl, another worker is still refused
    time.sleep(2.6)
    with deadline_scope(0.3), pytest.raises((LLMOverloaded, LLMDeadlineExceeded)):
        b.acquire("generation")
    assert get_global_slots().snapshot()["renewals"] >= 1
    # a CRASHED worker stops renewing (simulated: the process no longer tracks the lease; Redis still has it)
    with get_global_slots()._held_lock:
        get_global_slots()._held.pop(slot.lease.id, None)
    t0 = time.monotonic()
    with deadline_scope(4.0):                           # without renewal the lease lapses within one ttl
        b.acquire("generation").finish()
    assert time.monotonic() - t0 < 3.0, "a dead worker's slot must free up within about one lease ttl"


@needs_redis
def test_the_background_cap_is_global(shared):
    # total 4, reserve 2 -> background may hold 2 slots across ALL workers; interactive still gets in
    a, b = shared(), shared()
    j1, j2 = a.acquire("judge"), b.acquire("judge")
    with deadline_scope(0.4), pytest.raises((LLMOverloaded, LLMDeadlineExceeded)):
        a.acquire("judge")
    with deadline_scope(1.0):
        r = b.acquire("rerank")
    r.finish(); j1.finish(); j2.finish()


@needs_redis
def test_tenant_fairness_is_work_conserving_across_workers(shared):
    a, b = shared(llm_tenant_max_share=0.5, llm_purpose_limits={"rerank": 4}), shared(
        llm_tenant_max_share=0.5, llm_purpose_limits={"rerank": 4})
    taken = []
    with llm_scope(tenant_id="tenant-x"):
        for _ in range(3):                       # cap is 2, but nobody else is active: all 3 are allowed
            with deadline_scope(1.0):
                taken.append(a.acquire("rerank"))
    with llm_scope(tenant_id="tenant-y"):
        with deadline_scope(1.0):
            taken.append(b.acquire("rerank"))     # another tenant arrives and gets the 4th slot
    for s in taken:
        s.finish()
    # now both tenants are active: X is held to its share
    with llm_scope(tenant_id="tenant-x"):
        x = [a.acquire("rerank"), a.acquire("rerank")]
    with llm_scope(tenant_id="tenant-y"):
        y = b.acquire("rerank")
    with llm_scope(tenant_id="tenant-x"), deadline_scope(0.4), pytest.raises((LLMOverloaded, LLMDeadlineExceeded)):
        a.acquire("rerank")                       # X over its share while Y is active -> refused
    for s in x + [y]:
        s.finish()


@needs_redis
def test_a_redis_outage_degrades_to_process_limits_and_is_counted(shared, monkeypatch):
    a = shared(llm_provider_max_concurrency=2)
    before = get_global_slots().degraded
    monkeypatch.setattr(redis_client, "get_redis", lambda: None)
    s1, s2 = a.acquire("generation"), a.acquire("generation")      # still admitted, by the process limit
    with deadline_scope(0.3), pytest.raises((LLMOverloaded, LLMDeadlineExceeded)):
        a.acquire("generation")                                       # and the process limit still holds
    assert get_global_slots().degraded >= before + 2
    s1.finish(); s2.finish()


def test_tenant_fairness_inside_one_process_without_redis():
    """X holds its share (2 of 4) and the pool is then full. One slot frees while X (asked first) and Y
    (another tenant) both wait: Y gets it, because X is at its share and someone else wants a slot."""
    g = LLMGovernor(_settings(redis_url="", llm_global_limits="off", llm_tenant_max_share=0.5,
                              llm_purpose_limits={"rerank": 4}, llm_purpose_queue_max=4))
    with llm_scope(tenant_id="X"):
        x = [g.acquire("rerank"), g.acquire("rerank")]
    with llm_scope(tenant_id="Z"):
        z = [g.acquire("rerank"), g.acquire("rerank")]
    results: dict[str, str] = {}
    tx = threading.Thread(target=want_on, args=(g, "X", "x3", results, 2.0))
    ty = threading.Thread(target=want_on, args=(g, "Y", "y1", results, 2.0))
    tx.start(); time.sleep(0.15); ty.start(); time.sleep(0.15)
    z[0].finish()                                    # one slot frees up
    time.sleep(0.5)
    assert results.get("y1") == "admitted", results
    assert "x3" not in results, "X is over its share while another tenant waits; it must keep waiting"
    x[0].finish()                                    # X drops below its share: now it may proceed
    tx.join(4); ty.join(4)
    assert results.get("x3") == "admitted", results
    x[1].finish(); z[1].finish()


def want_on(gov, tenant, name, results, deadline_s):
    with llm_scope(tenant_id=tenant), deadline_scope(deadline_s):
        try:
            slot = gov.acquire("rerank")
            results[name] = "admitted"
            time.sleep(0.3)
            slot.finish()
        except Exception as exc:  # noqa: BLE001
            results[name] = type(exc).__name__


# ---------------------------------------------------------------------------------------------------
# rerank lifecycle vocabulary
# ---------------------------------------------------------------------------------------------------

def _chunks(n=6):
    return [RetrievedChunk(chunk_id=f"c{i}", document_id="d", collection_id="col", text=f"passage {i} " * 30,
                           score=1.0 - i / 20, node_type=NodeType.TEXT, retrieved_via="hybrid", page_number=1)
            for i in range(n)]


def _reranker(score_fn, **over):
    s = SimpleNamespace(
        rerank_timeout_ms=over.pop("rerank_timeout_ms", 2000), rerank_backend="llm", cache_enabled=False,
        rerank_input_k=6, rerank_min_score=0.0, resolved_rerank_top_k=6, rerank_top_k=0,
        llm_context_tokens=8192, llm_context_safety_margin=512, reranker_version="t",
    )
    for k, v in over.items():
        setattr(s, k, v)
    return LLMReranker(score_fn=score_fn, settings=s)


@pytest.mark.parametrize("score_fn,outcome,category", [
    (lambda q, c: [0.9 - i / 10 for i in range(len(c))], "completed", ""),
    (lambda q, c: (_ for _ in ()).throw(ValueError("provider said no")), "provider_error", "provider_error"),
    (lambda q, c: [0.5], "provider_error", "score_mismatch"),
])
def test_rerank_outcome_vocabulary(score_fn, outcome, category):
    r = _reranker(score_fn)
    chunks = _chunks()
    order = [c.chunk_id for c in chunks]
    out = r.rerank("q", chunks, top_k=5)
    st = r.last_stats
    assert st.outcome == outcome and st.error_category == category
    assert st.fallback_used is (outcome != "completed")
    assert st.request_id
    if outcome != "completed":
        assert [c.chunk_id for c in out] == order[:5], "retrieval order is preserved on failure"
        assert st.status == "degraded" and not st.reranked


def test_overload_and_breaker_map_to_skipped_overloaded(monkeypatch):
    from app.core import llm_governor

    gov = get_governor()
    gov.reset()

    def refuse(q, c):
        raise LLMOverloaded("rerank: queue full", "rerank")

    r = _reranker(refuse)
    r.rerank("q", _chunks(), top_k=5)
    assert r.last_stats.outcome == "skipped_overloaded" and r.last_stats.error_category == "overloaded"
    d = r.last_stats.as_dict()
    assert d["outcome"] == "skipped_overloaded" and d["fallback_used"] is True


def test_cancellation_maps_to_cancelled():
    def cancelled(q, c):
        raise LLMCancelled("rerank: cancelled while queued", "rerank")

    r = _reranker(cancelled)
    r.rerank("q", _chunks(), top_k=5)
    assert r.last_stats.outcome == "cancelled" and r.last_stats.cancel_attempted


def test_a_worker_that_ignores_its_deadline_is_counted_as_abandoned_until_it_ends():
    """The safety net: if work does NOT stop at the deadline (here a sleep unrelated to any socket), the
    reranker still returns on time, and the abandoned gauge shows it until the worker really finishes."""
    gov = get_governor()
    gov.reset()

    def stubborn(q, c):
        time.sleep(1.6)
        return [0.5] * len(c)

    r = _reranker(stubborn, rerank_timeout_ms=300)
    t0 = time.monotonic()
    r.rerank("q", _chunks(), top_k=5)
    assert time.monotonic() - t0 < 1.2, "the caller must not wait for the stubborn worker"
    st = r.last_stats
    assert st.outcome == "timed_out" and st.abandoned and st.cancel_attempted
    assert gov.snapshot()["abandoned"]["active"] == 1
    deadline = time.monotonic() + 3
    while gov.snapshot()["abandoned"]["active"] and time.monotonic() < deadline:
        time.sleep(0.05)
    snap = gov.snapshot()["abandoned"]
    assert snap["active"] == 0 and snap["total"] == 1 and snap["resolved"] == 1


from test_llm_governor import hanging  # noqa: E402,F401  (fixture: a real socket server that holds requests)


def test_a_timed_out_rerank_records_how_it_ended(hanging):
    """Against a real server that never answers: the pass ends at its deadline, says why in the shared
    vocabulary, shows the connection was closed, leaves nothing running, and the ledger can group the
    pass by request id."""
    server, settings = hanging
    s = settings.model_copy(update={
        "rerank_timeout_ms": 1500, "rerank_backend": "llm", "cache_enabled": False, "rerank_input_k": 4,
        "rerank_min_score": 0.0,
    })
    reranker = LLMReranker(settings=s)
    t0 = time.monotonic()
    reranker.rerank("what is x?", _chunks(4), top_k=3)
    elapsed = time.monotonic() - t0
    st = reranker.last_stats
    time.sleep(0.4)
    assert elapsed < 3.0
    assert st.outcome == "timed_out" and st.error_category == "timeout" and st.fallback_used
    assert st.model_calls == 1 and st.connection_closed_on_deadline and st.cancel_attempted
    assert st.request_id and not st.abandoned
    records = get_ledger().for_request(st.request_id)
    assert len(records) == 1
    rec = records[0]
    assert rec.outcome == "timed_out" and rec.workload == "interactive" and rec.purpose == "rerank"
    assert rec.deadline_ms and rec.overrun_ms < 800, "the call must end near its deadline, not keep running"
    assert server.arrivals == 1 and server.disconnects == 1
    assert get_governor().snapshot()["abandoned"]["active"] == 0
