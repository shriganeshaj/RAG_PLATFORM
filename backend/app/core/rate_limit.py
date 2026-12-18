"""
Request rate limiting that holds across workers.

Two limiters share one mechanism (a fixed window counted in Redis, falling back to
the process when Redis is not configured or is down):

  * RateLimitMiddleware  - per client IP, for every request (RATE_LIMIT_ENABLED).
  * check_quota          - per authenticated USER, for the endpoints that cost money
                           (chat, summarize, upload). An IP limit alone lets one
                           account behind a NAT or a rotating proxy spend the LLM
                           budget freely, and throttles a whole office for one user.

Why Redis: a counter in process memory is per worker, so N workers allow N times the
limit and a restart forgets everything. With REDIS_URL set, every worker increments the
same key, so the limit is the limit. Without Redis the limiter is process-local and
exactly as strong as one worker; docs/PRODUCTION.md says to run ONE worker then.

Failure mode: a Redis outage must not take the API down, so the limiter then degrades to
the local window instead of refusing everyone (fail-open to a weaker limit, never to no
limit).
"""
from __future__ import annotations

import math
import threading
import time
from collections import defaultdict, deque
from typing import Optional

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.core import redis_client
from app.core.hardening import client_ip

#: Never rate limited: liveness/readiness probes must keep answering under load.
EXEMPT_PATHS = ("/healthz", "/readyz")

# A local limiter that never forgets a key grows with every distinct client ever seen
# (and a spoofed-IP flood makes that unbounded), so idle keys are swept periodically.
_SWEEP_EVERY = 1024
_MAX_KEYS = 50_000


class RateLimiter:
    """Allow up to `max_requests` per `window_seconds` per key (sliding window, in
    process). `now` is passed in so the core logic is deterministic and testable."""

    def __init__(self, max_requests: int, window_seconds: float = 60.0):
        self.max_requests = max_requests
        self.window = window_seconds
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()
        self._calls = 0

    def allow(self, key: str, now: float) -> bool:
        with self._lock:
            self._calls += 1
            if self._calls % _SWEEP_EVERY == 0 or len(self._hits) > _MAX_KEYS:
                self._sweep(now)
            dq = self._hits[key]
            cutoff = now - self.window
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= self.max_requests:
                return False
            dq.append(now)
            return True

    def retry_after(self, key: str, now: float) -> int:
        with self._lock:
            dq = self._hits.get(key)
            if not dq:
                return 1
            return max(1, math.ceil(dq[0] + self.window - now))

    def _sweep(self, now: float) -> None:
        cutoff = now - self.window
        for key in [k for k, dq in self._hits.items() if not dq or dq[-1] <= cutoff]:
            del self._hits[key]
        if len(self._hits) > _MAX_KEYS:  # still too many live keys: drop the oldest half
            for key, _ in sorted(self._hits.items(), key=lambda kv: kv[1][-1] if kv[1] else 0)[: len(self._hits) // 2]:
                del self._hits[key]


class SharedWindowLimiter:
    """`limit` events per `window` seconds per key, counted in Redis when it is
    configured (so every worker shares one count) and in-process otherwise."""

    def __init__(self, name: str, limit: int, window_seconds: float):
        self.name = name
        self.limit = int(limit)
        self.window = float(window_seconds)
        self._local = RateLimiter(max(1, self.limit), self.window)

    def hit(self, key: str, cost: int = 1) -> tuple[bool, int]:
        """Count `cost` events for `key`. Returns (allowed, seconds until a retry can work)."""
        if self.limit <= 0:
            return True, 0
        now = time.time()
        bucket = int(now // self.window)
        redis_key = redis_client.key("rl", self.name, key, str(bucket))

        def count(r):
            # One round trip: INCRBY and EXPIRE in a single pipeline (a counter must never be
            # left without a TTL, and two sequential calls double the latency of every request).
            pipe = r.pipeline(transaction=False)
            pipe.incrby(redis_key, max(1, cost))
            pipe.expire(redis_key, int(self.window) * 2)
            return int(pipe.execute()[0])

        used = redis_client.safely(count, default=None)
        if used is not None:
            if used > self.limit:
                return False, max(1, int((bucket + 1) * self.window - now) + 1)
            return True, 0
        # No Redis (or it is down): the process-local window.
        for _ in range(max(1, cost)):
            if not self._local.allow(key, now):
                return False, self._local.retry_after(key, now)
        return True, 0


class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(
        self, app, max_requests: int, window_seconds: float = 60.0, trusted_proxies: str = "",
    ):
        super().__init__(app)
        self.limiter = SharedWindowLimiter("ip", max_requests, window_seconds)
        self.trusted_proxies = trusted_proxies

    async def dispatch(self, request: Request, call_next):
        if request.url.path in EXEMPT_PATHS or request.method == "OPTIONS":
            return await call_next(request)
        # Behind a load balancer the peer address is the balancer's: keying on it
        # would put every user in ONE bucket. client_ip() resolves the real client
        # from X-Forwarded-For, but only when the peer is a configured proxy.
        client = client_ip(request, self.trusted_proxies)
        # Off the event loop: with Redis this is a network round trip, and a stall (Redis down:
        # up to its socket timeout) must not freeze every other request on this worker.
        allowed, retry_after = await run_in_threadpool(self.limiter.hit, client)
        if not allowed:
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded. Try again shortly."},
                headers={"Retry-After": str(retry_after)},
            )
        return await call_next(request)


# ─── Per-user quotas for the expensive endpoints ─────────────────────────────

#: name -> (settings attribute holding the limit, window seconds)
QUOTAS = {
    "chat": ("quota_chat_per_minute", 60.0),
    "summarize": ("quota_summarize_per_hour", 3600.0),
    "upload": ("quota_upload_per_hour", 3600.0),
}

_quota_limiters: dict[tuple[str, int], SharedWindowLimiter] = {}
_quota_lock = threading.Lock()


def _quota_limiter(name: str, limit: int, window: float) -> SharedWindowLimiter:
    with _quota_lock:
        limiter = _quota_limiters.get((name, limit))
        if limiter is None:
            limiter = _quota_limiters[(name, limit)] = SharedWindowLimiter(f"q:{name}", limit, window)
        return limiter


def check_quota(identity, name: str, cost: int = 1, settings=None) -> None:
    """Raise HTTP 429 (with Retry-After) when this signed-in user has used up their
    quota for `name`. Does nothing for an identity-less caller: that only happens on an
    explicitly open, single-user deployment, where there is no one to apportion between."""
    user_id = getattr(identity, "user_id", None)
    if not user_id:
        return
    from app.core.config import get_settings

    settings = settings or get_settings()
    attr, window = QUOTAS[name]
    limit = int(getattr(settings, attr, 0) or 0)
    if limit <= 0:
        return
    allowed, retry_after = _quota_limiter(name, limit, window).hit(user_id, cost)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"You have reached the limit for this action ({limit} per "
                   f"{'minute' if window <= 60 else 'hour'}). Try again shortly.",
            headers={"Retry-After": str(retry_after)},
        )


def reset_for_tests() -> None:
    with _quota_lock:
        _quota_limiters.clear()
