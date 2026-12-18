"""Optional Redis connection, shared by the cache, rate limiter, stop flags and
progress mirror.

Redis here is an ACCELERATOR and a coordination point, never the source of
truth: finished summaries live in the durable store (SQLite), and every caller
must keep working when Redis is absent, slow or flushed. So:

  - `REDIS_URL` empty (the default) means disabled; `get_redis()` returns None.
  - A failed connection or command never raises into the caller. After a failure
    the client is treated as down for a short cooldown, so a dead Redis costs
    one short timeout per cooldown instead of one per call.

Eviction policy (set in docker-compose.yml): `maxmemory-policy volatile-lru`.
That policy only ever evicts keys that HAVE a TTL, so:
  - every cache key and rate-limit bucket is written WITH a TTL (evictable);
  - control keys (stop flags, active-job progress) are written WITHOUT one while
    the job runs (never evicted), and given a short TTL once it finishes.
"""
from __future__ import annotations

import sys
import threading
import time
import uuid
from typing import Any, Callable, Optional, TypeVar

from app.core.config import get_settings
from app.core.logger import get_logger

logger = get_logger(__name__)

T = TypeVar("T")

_COOLDOWN_SECONDS = 10.0
_lock = threading.Lock()
_client: Any = None
_client_url: str = ""
_down_until: float = 0.0


def redact_url(url: str) -> str:
    """`redis://:secret@host:6379/0` -> `redis://***@host:6379/0`: a connection string
    may carry the password and must never be logged whole."""
    try:
        from urllib.parse import urlsplit, urlunsplit

        parts = urlsplit(url)
        if parts.password or parts.username:
            host = parts.hostname or ""
            if parts.port:
                host += f":{parts.port}"
            return urlunsplit((parts.scheme, f"***@{host}", parts.path, parts.query, parts.fragment))
    except ValueError:
        return "<redis url>"
    return url


#: Identifies THIS process in Redis. A job's mirror names its owner, and the owner's
#: heartbeat key is how another process (or this one after a restart) tells a live
#: sibling from a dead one.
INSTANCE_ID = uuid.uuid4().hex
_HEARTBEAT_TTL = 20
_HEARTBEAT_EVERY = 5.0
_heartbeat_started = False


def _beat() -> None:
    safely(lambda r: r.set(key("instance", INSTANCE_ID), "1", ex=_HEARTBEAT_TTL))


def ensure_heartbeat() -> None:
    """Start (once) the daemon that keeps this process's liveness key fresh. A no-op
    without Redis. A crashed process stops beating and its key expires within
    `_HEARTBEAT_TTL`, which is what lets recovery adopt its orphaned jobs."""
    global _heartbeat_started
    if _heartbeat_started or not (getattr(get_settings(), "redis_url", "") or ""):
        return
    with _lock:
        if _heartbeat_started:
            return
        _heartbeat_started = True

    def loop() -> None:
        while True:
            _beat()
            time.sleep(_HEARTBEAT_EVERY)

    _beat()
    threading.Thread(target=loop, name="redis-heartbeat", daemon=True).start()


def instance_alive(instance_id: str) -> bool:
    """Is the process that owns a job still beating? False when it is not, and also
    when Redis cannot say, since an unprovable owner must not keep a job alive."""
    if not instance_id:
        return False
    if instance_id == INSTANCE_ID:
        return True
    return bool(safely(lambda r: r.exists(key("instance", instance_id)), default=False))


def key(*parts: str) -> str:
    """Namespaced key, e.g. key("llm", digest) -> "rag:llm:<digest>"."""
    prefix = getattr(get_settings(), "redis_key_prefix", "rag:")
    return prefix + ":".join(parts)


def get_redis() -> Optional[Any]:
    """The shared client, or None when Redis is disabled or currently down."""
    global _client, _client_url
    settings = get_settings()
    url = getattr(settings, "redis_url", "") or ""
    if not url:
        return None
    if time.time() < _down_until:
        return None
    with _lock:
        if _client is None or _client_url != url:
            try:
                import redis

                _client = redis.Redis.from_url(
                    url, decode_responses=True,
                    socket_connect_timeout=0.5, socket_timeout=1.5,
                    health_check_interval=30,
                )
                _client_url = url
            except Exception:  # noqa: BLE001
                logger.warning("Could not build a Redis client for %s.", redact_url(url), exc_info=True)
                _mark_down()
                return None
    return _client


def _mark_down() -> None:
    global _down_until
    _down_until = time.time() + _COOLDOWN_SECONDS


class RedisOpStats:
    """Per-process Redis access accounting: how long lookups take, how often they fail or are skipped
    because the client is cooling down, and (where a caller says so) hit/miss.

    Redis is an accelerator, so a slow or flapping one costs latency without ever raising; before this
    the only signal was a log line. Counters are per PROCESS (each worker has its own connection and its
    own cool-down); the diagnostics API labels them that way rather than pretending they are global.
    """

    _SAMPLES = 2000

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with getattr(self, "_lock", threading.Lock()):
            self.ops: dict[str, dict] = {}
            self.lookups: dict[str, dict] = {}
            self.since = time.time()

    def _op(self, name: str) -> dict:
        op = self.ops.get(name)
        if op is None:
            op = self.ops[name] = {"calls": 0, "errors": 0, "skipped_down": 0, "ms": []}
        return op

    def record(self, op: str, ms: float, ok: bool) -> None:
        with self._lock:
            o = self._op(op or "unlabelled")
            o["calls"] += 1
            if not ok:
                o["errors"] += 1
            o["ms"].append(ms)
            if len(o["ms"]) > self._SAMPLES:
                del o["ms"][: len(o["ms"]) - self._SAMPLES]

    def skipped(self, op: str) -> None:
        with self._lock:
            self._op(op or "unlabelled")["skipped_down"] += 1

    def lookup(self, kind: str, hit: bool) -> None:
        with self._lock:
            entry = self.lookups.setdefault(kind, {"hits": 0, "misses": 0})
            entry["hits" if hit else "misses"] += 1

    def snapshot(self) -> dict:
        def pct(values: list[float], q: float) -> Optional[float]:
            if not values:
                return None
            ordered = sorted(values)
            return round(ordered[min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))], 3)

        with self._lock:
            ops = {
                name: {
                    "calls": o["calls"], "errors": o["errors"], "skipped_down": o["skipped_down"],
                    "error_rate": round(o["errors"] / o["calls"], 4) if o["calls"] else None,
                    "p50_ms": pct(o["ms"], 0.5), "p95_ms": pct(o["ms"], 0.95), "p99_ms": pct(o["ms"], 0.99),
                    "samples": len(o["ms"]),
                }
                for name, o in sorted(self.ops.items())
            }
            lookups = {}
            for kind, e in sorted(self.lookups.items()):
                total = e["hits"] + e["misses"]
                lookups[kind] = {**e, "hit_rate": round(e["hits"] / total, 4) if total else None}
            return {"since": self.since, "ops": ops, "lookups": lookups}


_STATS = RedisOpStats()


def stats() -> RedisOpStats:
    return _STATS


def _caller_label(depth: int = 2) -> str:
    """`rate_limit.hit`, `cancellation.request_cancel`: who is talking to Redis, taken from the call stack
    so no call site (or test double of `safely`) has to change its signature to be accounted for."""
    try:
        frame = sys._getframe(depth)
        module = str(frame.f_globals.get("__name__", "")).rsplit(".", 1)[-1]
        name = frame.f_code.co_name
        if name in ("<lambda>", "<listcomp>", "<genexpr>"):          # a nested callable: name its parent
            parent = frame.f_back
            name = parent.f_code.co_name if parent is not None else name
        return f"{module}.{name}"
    except Exception:  # noqa: BLE001
        return "unlabelled"


def safely(fn: Callable[[Any], T], default: Optional[T] = None) -> Optional[T]:
    """Run `fn(redis_client)`; on any Redis failure return `default` and back off.

    The one door every caller goes through, so "Redis is down" is handled in one
    place and never propagates into summarization or chat. Every access is accounted for in
    `RedisOpStats` (latency, failures, calls skipped while cooling down), labelled by its caller."""
    client = get_redis()
    op = _caller_label()
    if client is None:
        if getattr(get_settings(), "redis_url", "") or "":
            _STATS.skipped(op)      # configured, but down / cooling down: a real degraded event
        return default
    started = time.perf_counter()
    try:
        result = fn(client)
        _STATS.record(op, (time.perf_counter() - started) * 1000.0, True)
        return result
    except Exception as exc:  # noqa: BLE001 — redis.RedisError and OS-level errors alike
        _STATS.record(op, (time.perf_counter() - started) * 1000.0, False)
        logger.warning("Redis unavailable (%s); continuing without it for %.0fs.", exc, _COOLDOWN_SECONDS)
        _mark_down()
        return default


def reset_for_tests() -> None:
    global _client, _client_url, _down_until, _heartbeat_started
    _STATS.reset()
    with _lock:
        _client, _client_url, _down_until = None, "", 0.0
        _heartbeat_started = False
