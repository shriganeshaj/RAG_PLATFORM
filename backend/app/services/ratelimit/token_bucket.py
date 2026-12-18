"""Token-bucket rate limiter for LLM calls: requests/min AND tokens/min.

Two buckets are checked and charged TOGETHER, atomically — a call that passes the
request bucket but not the token bucket must not consume a request slot. With
Redis that atomicity comes from one Lua script (Redis runs scripts to completion
without interleaving), which is what makes the limit correct across many worker
processes. Without Redis the same maths runs in-process behind a lock, so a
single-process deployment is still limited correctly.

Time comes from Redis's own clock (`TIME`) inside the script, so workers on
different machines with drifting clocks still agree.

Each bucket holds up to one minute of budget (capacity = rate per minute) and
refills continuously. A call whose token cost exceeds capacity is clamped to
capacity, otherwise it could never be admitted.
"""
from __future__ import annotations

import random
import threading
import time
from typing import Any, Optional

from app.core import redis_client
from app.core.logger import get_logger

logger = get_logger(__name__)

# KEYS[1]=request bucket, KEYS[2]=token bucket
# ARGV: req_cap, req_per_ms, tok_cap, tok_per_ms, req_cost, tok_cost, ttl_ms
# Returns 0 when admitted (and charged), else milliseconds to wait (nothing charged).
_LUA = """
local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)

local function level(key, cap, per_ms)
  local d = redis.call('HMGET', key, 'v', 'ts')
  local v, ts = tonumber(d[1]), tonumber(d[2])
  if v == nil then v, ts = cap, now end
  return math.min(cap, v + math.max(0, now - ts) * per_ms)
end

local req_cap, req_rate = tonumber(ARGV[1]), tonumber(ARGV[2])
local tok_cap, tok_rate = tonumber(ARGV[3]), tonumber(ARGV[4])
local req_cost, tok_cost = tonumber(ARGV[5]), tonumber(ARGV[6])
local ttl = tonumber(ARGV[7])

local wait = 0
local rv, tv = 0, 0
if req_cap > 0 then
  rv = level(KEYS[1], req_cap, req_rate)
  if rv < req_cost then wait = math.max(wait, math.ceil((req_cost - rv) / req_rate)) end
end
if tok_cap > 0 then
  tv = level(KEYS[2], tok_cap, tok_rate)
  if tv < tok_cost then wait = math.max(wait, math.ceil((tok_cost - tv) / tok_rate)) end
end
if wait > 0 then return wait end

if req_cap > 0 then
  redis.call('HSET', KEYS[1], 'v', rv - req_cost, 'ts', now)
  redis.call('PEXPIRE', KEYS[1], ttl)
end
if tok_cap > 0 then
  redis.call('HSET', KEYS[2], 'v', tv - tok_cost, 'ts', now)
  redis.call('PEXPIRE', KEYS[2], ttl)
end
return 0
"""


class RateLimitTimeout(RuntimeError):
    """Could not get a slot within the maximum wait."""


class _LocalBuckets:
    """In-process fallback with identical semantics to the Lua script."""

    def __init__(self, rpm: int, tpm: int) -> None:
        self.rpm, self.tpm = rpm, tpm
        self._lock = threading.Lock()
        self._req = float(rpm)
        self._tok = float(tpm)
        self._ts = time.monotonic()

    def try_acquire(self, tokens: int) -> int:
        with self._lock:
            now = time.monotonic()
            elapsed_ms = (now - self._ts) * 1000.0
            self._ts = now
            if self.rpm > 0:
                self._req = min(self.rpm, self._req + elapsed_ms * self.rpm / 60000.0)
            if self.tpm > 0:
                self._tok = min(self.tpm, self._tok + elapsed_ms * self.tpm / 60000.0)
            wait = 0
            if self.rpm > 0 and self._req < 1:
                wait = max(wait, int((1 - self._req) / (self.rpm / 60000.0)) + 1)
            if self.tpm > 0 and self._tok < tokens:
                wait = max(wait, int((tokens - self._tok) / (self.tpm / 60000.0)) + 1)
            if wait:
                return wait
            if self.rpm > 0:
                self._req -= 1
            if self.tpm > 0:
                self._tok -= tokens
            return 0


class RateLimiter:
    def __init__(self, rpm: int = 0, tpm: int = 0, name: str = "llm") -> None:
        self.rpm, self.tpm, self.name = max(0, int(rpm)), max(0, int(tpm)), name
        self._local = _LocalBuckets(self.rpm, self.tpm)
        self._script: Any = None
        self._script_client: Any = None
        self.waited_seconds = 0.0
        self.throttled_calls = 0

    @property
    def enabled(self) -> bool:
        return self.rpm > 0 or self.tpm > 0

    def acquire(self, tokens: int = 0, max_wait: float = 120.0) -> float:
        """Block until a request of `tokens` tokens may proceed. Returns seconds
        waited. Raises RateLimitTimeout past `max_wait`."""
        if not self.enabled:
            return 0.0
        cost = max(1, int(tokens))
        if self.tpm:
            cost = min(cost, self.tpm)
        start = time.monotonic()
        while True:
            wait_ms = self._try(cost)
            if wait_ms == 0:
                waited = time.monotonic() - start
                if waited > 0:
                    self.waited_seconds += waited
                    self.throttled_calls += 1
                return waited
            if time.monotonic() - start + wait_ms / 1000.0 > max_wait:
                raise RateLimitTimeout(
                    f"Rate limit ({self.rpm} req/min, {self.tpm} tok/min) not available within {max_wait:.0f}s."
                )
            # Capped sleep + jitter: the budget may free up sooner (another worker
            # finished a smaller call), and jitter stops workers waking in lockstep.
            time.sleep(min(wait_ms / 1000.0, 2.0) + random.uniform(0, 0.05))

    def _try(self, cost: int) -> int:
        def run(client):
            if self._script is None or self._script_client is not client:
                self._script = client.register_script(_LUA)
                self._script_client = client
            return int(self._script(
                keys=[redis_client.key("rl", self.name, "req"), redis_client.key("rl", self.name, "tok")],
                args=[
                    self.rpm, (self.rpm / 60000.0) if self.rpm else 0,
                    self.tpm, (self.tpm / 60000.0) if self.tpm else 0,
                    1, cost, 120_000,
                ],
            ))

        remote = redis_client.safely(run, default=None)
        if remote is not None:
            return remote
        return self._local.try_acquire(cost)


_limiters: dict[tuple[int, int], RateLimiter] = {}
_limiters_lock = threading.Lock()


def get_rate_limiter(settings=None) -> Optional[RateLimiter]:
    """The shared limiter for the configured limits, or None when unlimited."""
    from app.core.config import get_settings

    settings = settings or get_settings()
    rpm = int(getattr(settings, "llm_rate_limit_rpm", 0) or 0)
    tpm = int(getattr(settings, "llm_rate_limit_tpm", 0) or 0)
    if rpm <= 0 and tpm <= 0:
        return None
    with _limiters_lock:
        if (rpm, tpm) not in _limiters:
            _limiters[(rpm, tpm)] = RateLimiter(rpm, tpm)
        return _limiters[(rpm, tpm)]
