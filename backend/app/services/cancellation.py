"""
Cooperative cancellation for chat answers and background jobs.

Nothing here kills a thread — Python cannot do that safely. Instead, the work
checks a flag at its own checkpoints (between pipeline stages, between embedding
batches, between LLM calls) and stops itself when the flag is set. A stop
therefore takes effect at the next checkpoint, which for an LLM call means
within one call's latency, not instantly.

The registry is in-memory and per process, matching the progress tracker it
serves: a restart stops all work anyway, so there is nothing to persist.
"""
from __future__ import annotations

import threading
import time

from app.core import redis_client

_TTL_SECONDS = 3600.0
# A CHAT answer is not a tracked job: nothing ever calls expire_cancel for it, so its stop
# flag would sit in Redis forever, and `volatile-lru` can only evict keys that have a TTL.
# Chat cancels therefore carry this ceiling (a streamed answer takes minutes at most).
CHAT_STOP_TTL_SECONDS = 6 * 3600
_lock = threading.Lock()
_requested: dict[str, float] = {}


class JobCancelled(Exception):
    """Raised at a checkpoint when the work has been asked to stop."""


# Redis-side stop flag: visible to every worker and to the API process. For a JOB it is
# written with NO TTL: under `volatile-lru` a key without a TTL can never be evicted, so
# a pending stop cannot be lost to memory pressure. It gets a short TTL once the job
# finishes (see expire_cancel / progress.finish). A chat cancel passes `ttl` instead.
_REMOTE_CACHE_SECONDS = 1.0
_remote_checked: dict[str, tuple[float, bool]] = {}


def _stop_key(job_id: str) -> str:
    return redis_client.key("stop", job_id)


def request_cancel(job_id: str, ttl: int | None = None) -> None:
    with _lock:
        _prune_locked()
        _requested[job_id] = time.time()
    redis_client.safely(lambda r: r.set(_stop_key(job_id), "1", ex=ttl))


def expire_cancel(job_id: str, ttl: int) -> None:
    """Called when a job ends: the flag is no longer control state, make it evictable."""
    redis_client.safely(lambda r: r.expire(_stop_key(job_id), ttl))
    _remote_checked.pop(job_id, None)


def is_cancelled(job_id: str | None) -> bool:
    if not job_id:
        return False
    with _lock:
        if job_id in _requested:
            return True
    # Another process may have set it. Asked at most once a second per job, so a
    # tight per-item loop does not turn into a Redis round-trip per item.
    now = time.monotonic()
    checked = _remote_checked.get(job_id)
    if checked and now - checked[0] < _REMOTE_CACHE_SECONDS:
        return checked[1]
    hit = bool(redis_client.safely(lambda r: r.exists(_stop_key(job_id)), default=0))
    _remote_checked[job_id] = (now, hit)
    return hit


def raise_if_cancelled(job_id: str | None) -> None:
    if is_cancelled(job_id):
        raise JobCancelled(f"Stopped by user ({job_id}).")


def _prune_locked() -> None:
    cutoff = time.time() - _TTL_SECONDS
    for key in [k for k, t in _requested.items() if t < cutoff]:
        del _requested[key]
