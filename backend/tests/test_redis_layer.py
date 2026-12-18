"""Redis-backed behaviour: cache-aside + flush, rate limiter, stop flag, progress.

These run against a REAL Redis (the one from docker-compose.yml, port 6380) and
are skipped when none is reachable. Every test uses its own random key prefix and
cleans up only that prefix — never FLUSHALL, so it is safe next to other data.
The no-Redis paths run unconditionally.
"""
import os
import threading
import time
import uuid
from types import SimpleNamespace

import pytest

from app.core import redis_client
from app.services import cancellation
from app.services.progress import Job, ProgressTracker
from app.services.ratelimit.token_bucket import RateLimiter, _LocalBuckets
from app.services.summarization.summary_cache import SummaryCache

REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://127.0.0.1:6380/15")


def _reachable() -> bool:
    try:
        import redis

        redis.Redis.from_url(REDIS_URL, socket_connect_timeout=0.5).ping()
        return True
    except Exception:  # noqa: BLE001
        return False


needs_redis = pytest.mark.skipif(not _reachable(), reason=f"no Redis at {REDIS_URL}")


def _use(monkeypatch, url: str, prefix: str):
    settings = SimpleNamespace(
        redis_url=url, redis_key_prefix=prefix, redis_cache_ttl_seconds=600,
        redis_finished_job_ttl_seconds=30,
        llm_cost_per_1k_input_usd=1.0, llm_cost_per_1k_output_usd=2.0,
    )
    for target in (
        "app.core.redis_client.get_settings", "app.core.config.get_settings",
        "app.services.progress.get_settings",
    ):
        monkeypatch.setattr(target, lambda: settings)
    redis_client.reset_for_tests()
    return settings


@pytest.fixture
def rds(monkeypatch):
    prefix = f"test{uuid.uuid4().hex[:8]}:"
    _use(monkeypatch, REDIS_URL, prefix)
    client = redis_client.get_redis()
    yield client, prefix
    for k in client.scan_iter(match=prefix + "*"):
        client.delete(k)
    redis_client.reset_for_tests()


# ---------------------------------------------------------------- no Redis

def test_everything_works_with_redis_disabled(monkeypatch, tmp_path):
    _use(monkeypatch, "", "x:")
    assert redis_client.get_redis() is None
    cache = SummaryCache(tmp_path / "c.db")
    cache.put("k", "m", "out")
    assert cache.get("k") == "out" and cache.redis_hits == 0
    assert RateLimiter(rpm=0, tpm=0).acquire(100) == 0.0


def test_a_dead_redis_never_breaks_callers_and_fails_fast(monkeypatch, tmp_path):
    _use(monkeypatch, "redis://127.0.0.1:1/0", "x:")  # nothing listens on port 1
    cache = SummaryCache(tmp_path / "c.db")
    t0 = time.time()
    cache.put("k", "m", "out")
    assert cache.get("k") == "out"
    assert RateLimiter(rpm=100, tpm=0).acquire(10) == 0.0   # in-process fallback
    cancellation.request_cancel("job-dead")
    assert cancellation.is_cancelled("job-dead")
    assert time.time() - t0 < 5, "a dead Redis must cost one short timeout, not one per call"


def test_local_bucket_enforces_both_limits():
    b = _LocalBuckets(rpm=2, tpm=1000)
    assert b.try_acquire(100) == 0 and b.try_acquire(100) == 0
    assert b.try_acquire(100) > 0                      # request bucket empty
    b2 = _LocalBuckets(rpm=100, tpm=1000)
    assert b2.try_acquire(900) == 0
    assert b2.try_acquire(900) > 0                     # token bucket empty


def test_job_reports_eta_and_cache_hit_rate():
    job = Job(job_id="j", kind="summarization", label="x", current=25, total=100)
    job.stage_started_at = time.time() - 50
    job.calls, job.cache_hits, job.latency_sum_s = 3, 1, 6.0
    d = job.to_dict()
    assert 140 < d["eta_seconds"] < 160           # 50s for 25 items -> ~150s for 75
    assert d["cache_hit_rate"] == 0.25 and d["avg_latency_ms"] == 2000.0


# ------------------------------------------------------------------- Redis

@needs_redis
def test_cache_aside_survives_a_redis_flush(rds, tmp_path):
    client, prefix = rds
    cache = SummaryCache(tmp_path / "c.db")
    cache.put("key1", "m", "durable summary")

    rkey = redis_client.key("llm", "key1")
    assert client.get(rkey) == "durable summary"
    assert client.ttl(rkey) > 0, "cache entries must carry a TTL so volatile-lru can evict them"

    for k in client.scan_iter(match=prefix + "*"):   # "flush" Redis (own prefix only)
        client.delete(k)
    assert client.get(rkey) is None

    assert cache.get("key1") == "durable summary"     # served from SQLite...
    assert client.get(rkey) == "durable summary"      # ...and Redis re-warmed
    assert cache.get("key1") == "durable summary"
    assert cache.redis_hits == 1


@needs_redis
def test_rate_limiter_admits_exactly_the_limit_across_workers(rds):
    # 12 "workers" (separate limiter objects, as separate processes would be) all
    # race for a 10 req/min bucket. Atomicity means exactly 10 get through.
    admitted, lock = [], threading.Lock()

    def worker():
        lim = RateLimiter(rpm=10, tpm=0, name="race")
        if lim._try(1) == 0:
            with lock:
                admitted.append(1)

    threads = [threading.Thread(target=worker) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(admitted) == 10


@needs_redis
def test_a_denied_call_does_not_consume_a_request_slot(rds):
    client, _ = rds
    lim = RateLimiter(rpm=100, tpm=100, name="atomic")
    assert lim._try(101) > 0                     # token bucket cannot cover this
    assert lim._try(1) == 0                      # a small call still passes...
    v = float(client.hget(redis_client.key("rl", "atomic", "req"), "v"))
    assert 98.5 < v <= 99.0                      # ...and only THAT one was charged
    assert client.pttl(redis_client.key("rl", "atomic", "req")) > 0


@needs_redis
def test_stop_flag_is_shared_and_unevictable_while_active(rds):
    client, _ = rds
    cancellation.request_cancel("job-x")
    skey = redis_client.key("stop", "job-x")
    assert client.ttl(skey) == -1, "active control keys must have no TTL"

    cancellation._requested.clear()               # a different process: no local state
    cancellation._remote_checked.clear()
    assert cancellation.is_cancelled("job-x") is True

    cancellation.expire_cancel("job-x", 30)
    assert 0 < client.ttl(skey) <= 30


@needs_redis
def test_progress_is_visible_from_another_process_and_ttls_after_finish(rds):
    client, _ = rds
    a = ProgressTracker()
    a.start("job-p", "summarization", "book")
    a.stage("job-p", "summarizing", total=10)
    a.record_call("job-p", tokens_in=1000, tokens_out=200, latency_s=2.0)
    a.record_call("job-p", cache_hit=True)
    a._mirror("job-p", force=True)

    pkey = redis_client.key("progress", "job-p")
    assert client.ttl(pkey) == -1                 # running: never evicted

    b = ProgressTracker()                          # "the API process"
    seen = b.get("job-p")
    assert seen["tokens_in"] == 1000 and seen["tokens_out"] == 200
    assert seen["cache_hit_rate"] == 0.5
    assert seen["cost_usd"] == pytest.approx(1.0 + 0.4)
    assert any(j["job_id"] == "job-p" for j in b.snapshot())

    a.finish("job-p")
    assert 0 < client.ttl(pkey) <= 30             # finished: evictable, short-lived
    assert b.get("job-p")["status"] == "done"


def test_an_orphaned_running_job_is_shown_as_stalled():
    old = {"job_id": "j", "status": "running", "cancellable": True, "updated_at": time.time() - 3600}
    assert ProgressTracker._flag_stalled(old)["status"] == "stalled"
    fresh = {"job_id": "j", "status": "running", "cancellable": True, "updated_at": time.time()}
    assert ProgressTracker._flag_stalled(fresh)["status"] == "running"
    done = {"job_id": "j", "status": "done", "updated_at": time.time() - 3600}
    assert ProgressTracker._flag_stalled(done)["status"] == "done"
