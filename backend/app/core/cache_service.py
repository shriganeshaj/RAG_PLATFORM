"""Redis cache tier: cache-aside with versioned keys, single-flight and per-category accounting.

Redis here is an ACCELERATOR. Every path in this module answers one question the same way: "if the cache cannot
help, run the original operation". Nothing below can turn a successful computation into a failed request:
a connection error, a timeout, a malformed or oversized entry, a lease that is never released and a full Redis
all end in `compute()` being called (or its cached-nothing result being returned) -- never in an exception that
the cache raised. Exceptions raised by `compute()` itself are the caller's own and propagate untouched.

What makes a hit trustworthy (the part that matters more than the speed):

  * KEYS carry every input that can change the answer. A key is `<prefix>cache:v<schema>:<category>:<sha256>`;
    the digest covers the model/config versions, the tenant, the scope and -- for anything derived from indexed
    content -- the durable collection epoch (`app/core/cache_versions.py`). A change therefore changes the key:
    nothing is ever "invalidated" in Redis, old entries just become unreachable and age out under their TTL.
  * ENTRIES are small envelopes, `{v, c, t, m, d}`: schema, category, write time, meta, payload. A reader checks
    the schema and category, then hands `d`/`m` to the caller's `decode`, which re-validates (vector dimension,
    candidate-id set, ...) and may reject. Rejected and unparsable entries are deleted (they heal) and counted.
  * Retrieval entries hold chunk IDS and scores, never document text. A hit re-reads the content from the node
    store and re-applies the caller's authorization scope, so a revoked grant or an edited document cannot be
    served from here.

Concurrency: identical concurrent misses are collapsed onto one computation, in-process (a flight table) and across
workers (a short `SET NX PX` lease; followers poll for the leader's result for a bounded time and then compute
themselves). No lock is held while `compute()` runs, and a stuck leader costs a follower at most `wait_s`.

Privacy: keys are digests and nothing in this module logs a key, a query, a payload or an exception message --
only the category and the exception CLASS.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import random
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from app.core.config import get_settings
from app.core.logger import get_logger

logger = get_logger(__name__)

#: Bump to orphan every entry written by an older envelope/payload layout.
SCHEMA = 1

EMBEDDING = "embedding"
RETRIEVAL_DENSE = "retrieval_dense"
RETRIEVAL_SPARSE = "retrieval_sparse"
RETRIEVAL_EXACT = "retrieval_exact"
RETRIEVAL_FINAL = "retrieval_final"
RERANK = "rerank"
ANSWER = "answer"
CATEGORIES = (EMBEDDING, RETRIEVAL_DENSE, RETRIEVAL_SPARSE, RETRIEVAL_EXACT, RETRIEVAL_FINAL, RERANK, ANSWER)

# category -> (enable setting, ttl setting, default ttl s, default follower wait s)
_CATEGORY_SETTINGS: dict[str, tuple[str, str, int, float]] = {
    EMBEDDING: ("cache_embedding_enabled", "cache_embedding_ttl_s", 86_400, 2.0),
    RETRIEVAL_DENSE: ("cache_retrieval_stages_enabled", "cache_retrieval_ttl_s", 900, 3.0),
    RETRIEVAL_SPARSE: ("cache_retrieval_stages_enabled", "cache_retrieval_ttl_s", 900, 3.0),
    RETRIEVAL_EXACT: ("cache_retrieval_stages_enabled", "cache_retrieval_ttl_s", 900, 3.0),
    RETRIEVAL_FINAL: ("cache_retrieval_final_enabled", "cache_retrieval_ttl_s", 900, 4.0),
    RERANK: ("cache_rerank_enabled", "cache_rerank_ttl_s", 1800, 12.0),
    ANSWER: ("answer_cache_enabled", "answer_cache_ttl_s", 1800, 30.0),
}
#: Categories that are OFF unless a setting says otherwise (everything else defaults on once Redis is configured). The stage
#: rankings are opt-in because they showed no benefit on the benchmark (see Settings.cache_retrieval_stages_enabled).
_DEFAULT_OFF = {ANSWER, RETRIEVAL_DENSE, RETRIEVAL_SPARSE, RETRIEVAL_EXACT}

_MISS = object()


# --------------------------------------------------------------------------------------------- hashing helpers

def stable_hash(*parts: Any, length: int = 40) -> str:
    """SHA-256 over the parts, unit-separated so ("ab","c") and ("a","bc") differ. Used for every key."""
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:length]


def query_fingerprint(text: str, *, casefold: bool = False) -> str:
    """Hash of a query after Unicode NFC + whitespace collapse. `casefold` is off by default: for embeddings and
    answers the casing of "IT" vs "it" is part of the question; retrieval/rerank use the repository's own
    `normalize_query` (which lowercases) and pass that text in."""
    t = " ".join(unicodedata.normalize("NFC", text or "").split())
    return stable_hash("q", t.casefold() if casefold else t)


def encode_vector(vector) -> dict:
    """float32 little-endian, base64: 4 KB for a 1024-d vector (JSON floats would be ~20 KB) and exact for vectors that
    were float32 already -- which the platform's L2-normalised embeddings are."""
    import numpy as np

    arr = np.asarray(vector, dtype="<f4")
    return {"dim": int(arr.shape[0]), "f32": base64.b64encode(arr.tobytes()).decode("ascii")}


def decode_vector(data: Any, expected_dim: int) -> Optional[list[float]]:
    """The vector, or None for anything that is not exactly `expected_dim` finite float32 values."""
    import numpy as np

    try:
        if not isinstance(data, dict) or int(data.get("dim", -1)) != expected_dim:
            return None
        raw = base64.b64decode(data["f32"], validate=True)
        if len(raw) != 4 * expected_dim:
            return None
        arr = np.frombuffer(raw, dtype="<f4")
        if not np.isfinite(arr).all():
            return None
        return arr.astype("float64").tolist()
    except Exception:  # noqa: BLE001 -- any malformed entry is a miss
        return None


def valid_vector(vector, expected_dim: int) -> bool:
    """A complete embedding: right length, all finite, not all zero."""
    try:
        n = len(vector)
        return n == expected_dim and all(math.isfinite(float(x)) for x in vector) and any(float(x) != 0.0 for x in vector)
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------------------------------- metrics

def _percentile(values: list[float], q: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))], 3)


class CacheMetrics:
    """Per-PROCESS counters (each worker has its own; the diagnostics payload says so). Redis-wide numbers
    (memory, evictions, keyspace hits) come from `INFO` and are global.

    `avoided_model_calls` and `est_time_saved_ms` are ESTIMATES by construction: on a hit they add what the ORIGINAL
    computation recorded about itself (its model calls, its wall time) minus this lookup's cost. They are kept
    apart from the ledger's completed-call counters on purpose -- an avoided call is not a call that happened.
    """

    COUNTERS = (
        "hit", "miss", "error", "bypass", "write", "write_skipped", "malformed", "stale",
        "collapsed", "peer_hit", "lease_acquired", "lease_timeout", "avoided_model_calls",
    )
    _SAMPLES = 2000

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with getattr(self, "_lock", threading.Lock()):
            self.cats: dict[str, dict] = {}
            self.invalidations: dict[str, int] = {}
            self.since = time.time()

    def _cat(self, category: str) -> dict:
        c = self.cats.get(category)
        if c is None:
            c = self.cats[category] = {k: 0 for k in self.COUNTERS}
            c.update(lookup_ms=[], write_ms=[], est_time_saved_ms=0.0)
        return c

    def count(self, category: str, name: str, n: int = 1) -> None:
        with self._lock:
            self._cat(category)[name] += n

    def timed(self, category: str, kind: str, ms: float) -> None:
        with self._lock:
            samples = self._cat(category)[f"{kind}_ms"]
            samples.append(ms)
            if len(samples) > self._SAMPLES:
                del samples[: len(samples) - self._SAMPLES]

    def saved(self, category: str, ms: float, calls: int) -> None:
        with self._lock:
            c = self._cat(category)
            c["est_time_saved_ms"] += max(0.0, ms)
            c["avoided_model_calls"] += max(0, int(calls))

    def invalidation(self, kind: str) -> None:
        with self._lock:
            self.invalidations[kind] = self.invalidations.get(kind, 0) + 1

    def snapshot(self) -> dict:
        with self._lock:
            out = {}
            for name in sorted(set(self.cats) | set(CATEGORIES)):      # a stable shape even before the first lookup
                c = self._cat(name)
                lookups = c["hit"] + c["miss"]
                out[name] = {
                    **{k: c[k] for k in self.COUNTERS},
                    "hit_rate": round(c["hit"] / lookups, 4) if lookups else None,
                    # Everything answered without running the computation: a stored entry, a result shared
                    # by a concurrent identical request in this process, or one computed by another worker.
                    "served_without_compute": c["hit"] + c["collapsed"] + c["peer_hit"],
                    "lookup_p50_ms": _percentile(c["lookup_ms"], 0.5),
                    "lookup_p95_ms": _percentile(c["lookup_ms"], 0.95),
                    "lookup_p99_ms": _percentile(c["lookup_ms"], 0.99),
                    "write_p50_ms": _percentile(c["write_ms"], 0.5),
                    "write_p95_ms": _percentile(c["write_ms"], 0.95),
                    "est_time_saved_ms": round(c["est_time_saved_ms"], 1),
                }
            return {"since": self.since, "categories": out, "invalidations": dict(self.invalidations)}


_METRICS = CacheMetrics()


def metrics() -> CacheMetrics:
    return _METRICS


# --------------------------------------------------------------------------------------------------- settings

def _cfg(name: str, default: Any) -> Any:
    return getattr(get_settings(), name, default)


def configured() -> bool:
    """Is a Redis cache tier meant to exist at all? (A URL, and neither the tier nor the legacy master switch off.)
    This is about CONFIGURATION, not health: a configured-but-down Redis still returns True, which is what keeps
    the process-local fallback caches switched off while Redis is merely unreachable -- they are not safe to use
    behind several workers."""
    return bool(_cfg("redis_url", "") and _cfg("cache_redis_enabled", True) and _cfg("cache_enabled", True))


def category_enabled(category: str) -> bool:
    flag, _ttl, _d, _w = _CATEGORY_SETTINGS[category]
    return configured() and bool(_cfg(flag, category not in _DEFAULT_OFF))


def category_ttl(category: str) -> float:
    _f, ttl_name, default, _w = _CATEGORY_SETTINGS[category]
    ttl = float(_cfg(ttl_name, default) or default)
    jitter = max(0.0, min(0.5, float(_cfg("cache_ttl_jitter", 0.1) or 0.0)))
    return max(1.0, ttl * (1.0 + random.uniform(-jitter, jitter)))


# ----------------------------------------------------------------------------------------------- the client

_RELEASE_LEASE = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"
)


class _Connection:
    """Dedicated pooled clients (sync and asyncio) for cache traffic, plus the breaker.

    Separate from `core/redis_client.py` on purpose: that client serves rate limits, stop flags and leases with
    generous timeouts and decode_responses=True; a cache lookup wants a SHORT timeout (a stalled Redis must cost a
    request a few hundred ms once, not 1.5 s on every call) and binary-safe values. Same server, same URL, same
    key prefix -- a separate pool, so cache traffic cannot exhaust the connections the coordination paths need.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._client: Any = None
        self._aclients: dict[int, Any] = {}
        self._sig: Optional[tuple] = None             # signature the sync client was built from
        self._asig: Optional[tuple] = None            # ... and the asyncio clients (independent: building one must not drop the other)
        self._down_until = 0.0
        self._last_warn = 0.0
        self._loop_warned = False

    def _signature(self) -> tuple:
        return (
            _cfg("redis_url", ""), int(_cfg("cache_redis_connect_timeout_ms", 250)),
            int(_cfg("cache_redis_socket_timeout_ms", 500)), int(_cfg("cache_redis_max_connections", 32)),
        )

    def available(self) -> bool:
        return configured() and time.monotonic() >= self._down_until

    def client(self) -> Any:
        """The sync client, or None when not configured / cooling down after a failure / called ON the event loop.

        A blocking Redis call on a running event loop would stall every other request in the process, so the sync API
        refuses to make one: the operation runs uncached (and a warning says where to look). Code that runs on the loop
        uses the `a*` methods; the pipeline itself is synchronous and runs on worker threads, where this never triggers."""
        if not self.available():
            return None
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass                                          # no loop in this thread: a worker thread, as intended
        else:
            if not self._loop_warned:
                self._loop_warned = True
                logger.warning(
                    "Cache tier: a synchronous cache call was made on the event loop and was skipped (uncached). "
                    "Use the async API (aget / aput / aget_or_compute) from async code."
                )
            return None
        sig = self._signature()
        with self._lock:
            if self._client is None or self._sig != sig:
                try:
                    import redis

                    pool = redis.BlockingConnectionPool.from_url(
                        sig[0], max_connections=max(1, sig[3]), timeout=max(0.05, sig[2] / 1000.0),
                        socket_connect_timeout=sig[1] / 1000.0, socket_timeout=sig[2] / 1000.0,
                        health_check_interval=30, decode_responses=False,
                    )
                    self._client = redis.Redis(connection_pool=pool)
                    self._sig = sig
                except Exception as exc:  # noqa: BLE001
                    self._tripped("connect", exc)
                    return None
            return self._client

    def aclient(self) -> Any:
        """An asyncio client bound to the RUNNING loop (a redis.asyncio client must not cross loops)."""
        if not self.available():
            return None
        try:
            loop_id = id(asyncio.get_running_loop())
        except RuntimeError:
            return None
        sig = self._signature()
        with self._lock:
            if self._asig != sig:
                self._aclients.clear()
                self._asig = sig
            client = self._aclients.get(loop_id)
            if client is None:
                try:
                    import redis.asyncio as aredis

                    client = aredis.Redis.from_url(
                        sig[0], max_connections=max(1, sig[3]),
                        socket_connect_timeout=sig[1] / 1000.0, socket_timeout=sig[2] / 1000.0,
                        health_check_interval=30, decode_responses=False,
                    )
                    self._aclients[loop_id] = client
                except Exception as exc:  # noqa: BLE001
                    self._tripped("connect", exc)
                    return None
            return client

    def _tripped(self, what: str, exc: BaseException) -> None:
        """Open the breaker for a cooldown. Logs the exception CLASS only, at most once per cooldown."""
        cooldown = max(0.5, float(_cfg("cache_redis_cooldown_s", 5.0)))
        now = time.monotonic()
        self._down_until = now + cooldown
        if now - self._last_warn >= cooldown:
            self._last_warn = now
            logger.warning("Cache tier: Redis %s failed (%s); running uncached for %.0fs.", what, type(exc).__name__, cooldown)

    def fail(self, category: str, what: str, exc: BaseException) -> None:
        _METRICS.count(category, "error")
        self._tripped(what, exc)

    def reset(self) -> None:
        with self._lock:
            self._client, self._sig, self._asig, self._down_until, self._last_warn = None, None, None, 0.0, 0.0
            self._aclients.clear()


_CONN = _Connection()


# ------------------------------------------------------------------------------------------------ envelopes

@dataclass
class Entry:
    data: Any
    meta: dict
    age_s: float


def _dumps(category: str, data: Any, meta: Optional[dict]) -> bytes:
    return json.dumps(
        {"v": SCHEMA, "c": category, "t": round(time.time(), 3), "m": meta or {}, "d": data},
        separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")


def _loads(raw: bytes, category: str) -> Optional[Entry]:
    try:
        obj = json.loads(raw)
        if not isinstance(obj, dict) or obj.get("v") != SCHEMA or obj.get("c") != category or "d" not in obj:
            return None
        meta = obj.get("m")
        return Entry(obj["d"], meta if isinstance(meta, dict) else {}, max(0.0, time.time() - float(obj.get("t", 0))))
    except Exception:  # noqa: BLE001 -- anything unparsable is a miss
        return None


@dataclass
class _Flight:
    done: threading.Event = field(default_factory=threading.Event)
    encoded: Optional[tuple] = None          # (data, meta) of a cacheable result; None => followers compute themselves


# --------------------------------------------------------------------------------------------------- service

class CacheService:
    def __init__(self) -> None:
        self._conn = _CONN
        self._inflight: dict[str, _Flight] = {}
        self._sf_lock = threading.Lock()
        self._ainflight: dict[str, "asyncio.Future"] = {}
        self._server_cache: tuple[float, dict] = (0.0, {})

    # -- state ---------------------------------------------------------------------------------------------

    def configured(self) -> bool:
        return configured()

    def available(self) -> bool:
        return self._conn.available()

    def enabled(self, category: str) -> bool:
        return category_enabled(category)

    def make_key(self, category: str, *parts: Any) -> str:
        prefix = _cfg("redis_key_prefix", "rag:")
        return f"{prefix}cache:v{SCHEMA}:{category}:{stable_hash(*parts)}"

    def _cap(self) -> int:
        return max(1024, int(_cfg("cache_max_value_bytes", 262_144)))

    # -- raw get / put / delete ----------------------------------------------------------------------------

    def _fetch(self, category: str, key: str) -> Optional[Entry]:
        """GET + parse. Counts miss / bypass / malformed / error; the caller counts a hit once it has decoded."""
        if not self.enabled(category):
            return None
        client = self._conn.client()
        if client is None:
            _METRICS.count(category, "bypass")
            return None
        started = time.perf_counter()
        try:
            raw = client.get(key)
        except Exception as exc:  # noqa: BLE001
            self._conn.fail(category, "GET", exc)
            return None
        _METRICS.timed(category, "lookup", (time.perf_counter() - started) * 1000.0)
        if raw is None:
            _METRICS.count(category, "miss")
            return None
        entry = _loads(raw, category) if len(raw) <= self._cap() * 2 else None
        if entry is None:
            _METRICS.count(category, "malformed")
            self._forget(client, key)
            return None
        return entry

    def get(self, category: str, key: str) -> Optional[Entry]:
        """A structurally valid entry or None. For callers that validate nothing further; counts the hit."""
        entry = self._fetch(category, key)
        if entry is not None:
            _METRICS.count(category, "hit")
        return entry

    def put(
        self, category: str, key: str, data: Any, meta: Optional[dict] = None, *, ttl: Optional[float] = None,
        nx: bool = False,
    ) -> bool:
        """Store with a TTL (always: every cache key stays evictable under volatile-lru). False if not stored."""
        if not self.enabled(category):
            return False
        try:
            payload = _dumps(category, data, meta)
        except (TypeError, ValueError):
            _METRICS.count(category, "write_skipped")
            return False
        if len(payload) > self._cap():
            _METRICS.count(category, "write_skipped")
            return False
        client = self._conn.client()
        if client is None:
            _METRICS.count(category, "bypass")
            return False
        started = time.perf_counter()
        try:
            client.set(key, payload, ex=int(math.ceil(ttl if ttl else category_ttl(category))), nx=nx)
        except Exception as exc:  # noqa: BLE001
            self._conn.fail(category, "SET", exc)
            return False
        _METRICS.timed(category, "write", (time.perf_counter() - started) * 1000.0)
        _METRICS.count(category, "write")
        return True

    def lookup(self, category: str, key: str, decode: Callable[[Any, dict], Any], *, ledger_purpose: Optional[str] = None) -> Any:
        """Read + validate in one step: the decoded value, or None. The hit is counted only after `decode` accepts the
        entry; one it rejects is counted `stale`, deleted, and reported as a miss. For callers that compute on their own
        schedule (retrieval stages submit work to a pool) rather than through `get_or_compute`."""
        started = time.perf_counter()
        got = self._try_hit(category, key, decode, ledger_purpose, started)
        return None if got is _MISS else got

    def store(
        self, category: str, key: str, data: Any, meta: Optional[dict] = None, *,
        ttl: Optional[float] = None, nx: bool = False,
    ) -> bool:
        """`put` after the same check `get_or_compute` applies: no write from an expired or cancelled request."""
        if not self.enabled(category) or not self._should_store(category, data, None):
            return False
        return self.put(category, key, data, meta, ttl=ttl, nx=nx)

    def delete(self, key: str) -> None:
        client = self._conn.client()
        if client is not None:
            self._forget(client, key)

    @staticmethod
    def _forget(client: Any, key: str) -> None:
        try:
            client.delete(key)
        except Exception:  # noqa: BLE001 -- healing a bad entry is best effort
            pass

    # -- cache-aside with single-flight --------------------------------------------------------------------

    def get_or_compute(
        self,
        category: str,
        key: str,
        compute: Callable[[], Any],
        *,
        encode: Callable[[Any], tuple[Any, dict]],
        decode: Callable[[Any, dict], Any],
        cacheable: Optional[Callable[[Any], bool]] = None,
        calls: Optional[Callable[[Any], int]] = None,
        ledger_purpose: Optional[str] = None,
        ttl: Optional[float] = None,
        nx: bool = False,
        wait_s: Optional[float] = None,
    ) -> tuple[Any, str]:
        """Return `(value, source)`; source is one of hit | miss | bypass | collapsed | peer.

        `encode(value) -> (data, meta)` and `decode(data, meta) -> value | None` are the caller's serialisation; a
        decode that returns None means "this entry does not fit the request" (stale, wrong dimension, ids that no
        longer resolve) and is treated as a miss. `cacheable(value)` is False for degraded results, which are
        returned but never stored. (There is deliberately no "has the world moved?" write guard: epochs only
        increase, so an entry written under a stale epoch is unreachable to any request that reads the current one and
        merely ages out; re-reading the epoch before every write cost a SQLite connection each time.) Hits, collapsed followers and peer hits all go through
        `decode`, so every caller receives its OWN object built from validated data.
        """
        started = time.perf_counter()
        use_tier = self.enabled(category)
        if use_tier:
            got = self._try_hit(category, key, decode, ledger_purpose, started)
            if got is not _MISS:
                return got, "hit"
        elif configured():
            _METRICS.count(category, "bypass")

        if not bool(_cfg("cache_singleflight_enabled", True)):
            return self._lead(category, key, compute, encode, cacheable, calls, ttl, nx, None), "miss"

        with self._sf_lock:
            flight = self._inflight.get(key)
            leader = flight is None
            if leader:
                flight = self._inflight[key] = _Flight()
        if not leader:
            got = self._follow(category, flight, decode, wait_s, started)
            if got is not _MISS:
                return got, "collapsed"
            return compute(), "miss"                     # the leader failed or produced nothing reusable

        try:
            # Another worker may already be computing this very key: wait (bounded) for its result.
            peer = self._peer_or_lease(category, key, decode, wait_s, use_tier)
            if peer[0] is not _MISS:
                flight.encoded = peer[2]
                _METRICS.count(category, "peer_hit")
                self._account_hit(category, peer[2][1], started, ledger_purpose)
                return peer[0], "peer"
            value = self._lead(category, key, compute, encode, cacheable, calls, ttl, nx, flight, peer[1])
            return value, "miss"
        finally:
            with self._sf_lock:
                self._inflight.pop(key, None)
            flight.done.set()

    def _try_hit(self, category, key, decode, ledger_purpose, started):
        entry = self._fetch(category, key)
        if entry is None:
            return _MISS
        try:
            value = decode(entry.data, entry.meta)
        except Exception:  # noqa: BLE001 -- a decode that blows up is a bad entry, not a failed request
            value = None
        if value is None:
            _METRICS.count(category, "stale")
            client = self._conn.client()
            if client is not None:
                self._forget(client, key)
            return _MISS
        _METRICS.count(category, "hit")
        self._account_hit(category, entry.meta, started, ledger_purpose)
        return value

    @staticmethod
    def _account_hit(category: str, meta: dict, started: float, ledger_purpose: Optional[str]) -> None:
        """What this hit avoided, from what the original computation recorded about itself. An ESTIMATE."""
        try:
            lookup_ms = (time.perf_counter() - started) * 1000.0
            _METRICS.saved(category, float(meta.get("ms", 0.0)) - lookup_ms, int(meta.get("calls", 0)))
            if ledger_purpose:
                from app.core.llm_ledger import get_ledger

                get_ledger().cache_hit(ledger_purpose)       # a separate counter: NOT a completed model call
        except Exception:  # noqa: BLE001
            pass

    def _follow(self, category, flight, decode, wait_s, started):
        timeout = self._wait_for(category, wait_s)
        if not flight.done.wait(timeout) or flight.encoded is None:
            return _MISS
        try:
            value = decode(*flight.encoded)
        except Exception:  # noqa: BLE001
            return _MISS
        if value is None:
            return _MISS
        _METRICS.count(category, "collapsed")
        return value

    def _wait_for(self, category: str, wait_s: Optional[float]) -> float:
        wait = float(wait_s if wait_s is not None else _CATEGORY_SETTINGS[category][3])
        try:
            from app.core.llm_governor import remaining_seconds

            left = remaining_seconds()
            if left is not None:
                wait = min(wait, max(0.0, left))
        except Exception:  # noqa: BLE001
            pass
        return max(0.0, wait)

    def _peer_or_lease(self, category, key, decode, wait_s, use_tier):
        """Cross-worker single-flight. Returns (value|_MISS, lease_token|None, encoded|None).

        Acquire `<key>:lk` with NX/PX. Got it => we compute (the token is returned for release). Someone else has it
        => poll for their result until it lands, the lease disappears (leader died or declined to cache) or the wait
        runs out -- then compute ourselves. Redis trouble anywhere => compute ourselves.
        """
        if not (use_tier and _cfg("cache_cross_worker_singleflight", True)):
            return _MISS, None, None
        client = self._conn.client()
        if client is None:
            return _MISS, None, None
        token = uuid.uuid4().hex
        lease_key = key + ":lk"
        lease_ms = max(1000, int(_cfg("cache_singleflight_lease_ms", 15000)))
        try:
            if client.set(lease_key, token, nx=True, px=lease_ms):
                _METRICS.count(category, "lease_acquired")
                return _MISS, token, None
        except Exception as exc:  # noqa: BLE001
            self._conn.fail(category, "LEASE", exc)
            return _MISS, None, None
        deadline = time.monotonic() + self._wait_for(category, wait_s)
        pause = 0.01
        while time.monotonic() < deadline:
            time.sleep(pause)
            pause = min(0.05, pause * 1.5)
            entry = self._fetch_quiet(category, key)
            if entry is not None:
                try:
                    value = decode(entry.data, entry.meta)
                except Exception:  # noqa: BLE001
                    value = None
                if value is not None:
                    return value, None, (entry.data, entry.meta)      # counted as peer_hit by the caller
            try:
                if not client.exists(lease_key):
                    break                                # the leader finished without a usable entry, or died
            except Exception as exc:  # noqa: BLE001
                self._conn.fail(category, "LEASE", exc)
                break
        _METRICS.count(category, "lease_timeout")
        return _MISS, None, None

    def _fetch_quiet(self, category: str, key: str) -> Optional[Entry]:
        """GET + parse without miss accounting (a poll is not a lookup)."""
        client = self._conn.client()
        if client is None:
            return None
        try:
            raw = client.get(key)
        except Exception as exc:  # noqa: BLE001
            self._conn.fail(category, "GET", exc)
            return None
        return _loads(raw, category) if raw is not None else None

    def _lead(self, category, key, compute, encode, cacheable, calls, ttl, nx, flight, lease=None):
        """Run the computation (no lock held) and store a cacheable result. Always releases the lease."""
        try:
            started = time.perf_counter()
            value = compute()
            took_ms = (time.perf_counter() - started) * 1000.0
            if self._should_store(category, value, cacheable):
                try:
                    data, meta = encode(value)
                    meta = {**(meta or {}), "ms": round(took_ms, 2), "calls": int(calls(value)) if calls else 0}
                    self.put(category, key, data, meta, ttl=ttl, nx=nx)
                    if flight is not None:
                        # Valid whether or not Redis accepted the write: in-process followers share it either way.
                        flight.encoded = (data, meta)
                except Exception:  # noqa: BLE001 -- failing to encode must not fail the request
                    _METRICS.count(category, "write_skipped")
                    logger.debug("Cache encode failed for category %s.", category, exc_info=True)
            return value
        finally:
            if lease:
                self._release(lease_key=key + ":lk", token=lease)

    def _should_store(self, category, value, cacheable) -> bool:
        try:
            if cacheable is not None and not cacheable(value):
                if self.enabled(category):                # without a tier there is nothing to "skip"
                    _METRICS.count(category, "write_skipped")
                return False
            from app.core.llm_governor import deadline_expired, is_cancelled

            if deadline_expired() or is_cancelled():     # an expired / cancelled request must not write
                _METRICS.count(category, "write_skipped")
                return False
            return True
        except Exception:  # noqa: BLE001
            return False

    def _release(self, *, lease_key: str, token: str) -> None:
        client = self._conn.client()
        if client is None:
            return
        try:
            client.eval(_RELEASE_LEASE, 1, lease_key, token)
        except Exception as exc:  # noqa: BLE001 -- the lease expires on its own (PX)
            self._conn.fail("lease", "RELEASE", exc)

    # -- asyncio API (FastAPI-native callers) --------------------------------------------------------------
    # The RAG pipeline itself is synchronous (Chroma and sqlite3 have no awaitable form) and runs on worker threads, so
    # it uses the sync API above. These are for code that runs ON the event loop and must not block it: they use
    # redis.asyncio, an in-process single-flight and the same envelope/validation; they do not take the cross-worker lease.

    async def aget(self, category: str, key: str) -> Optional[Entry]:
        if not self.enabled(category):
            return None
        client = self._conn.aclient()
        if client is None:
            _METRICS.count(category, "bypass")
            return None
        started = time.perf_counter()
        try:
            raw = await client.get(key)
        except Exception as exc:  # noqa: BLE001
            self._conn.fail(category, "GET", exc)
            return None
        _METRICS.timed(category, "lookup", (time.perf_counter() - started) * 1000.0)
        if raw is None:
            _METRICS.count(category, "miss")
            return None
        entry = _loads(raw, category) if len(raw) <= self._cap() * 2 else None
        if entry is None:
            _METRICS.count(category, "malformed")
            try:
                await client.delete(key)
            except Exception:  # noqa: BLE001
                pass
            return None
        _METRICS.count(category, "hit")
        return entry

    async def aput(
        self, category: str, key: str, data: Any, meta: Optional[dict] = None, *, ttl: Optional[float] = None,
        nx: bool = False,
    ) -> bool:
        if not self.enabled(category):
            return False
        try:
            payload = _dumps(category, data, meta)
        except (TypeError, ValueError):
            _METRICS.count(category, "write_skipped")
            return False
        if len(payload) > self._cap():
            _METRICS.count(category, "write_skipped")
            return False
        client = self._conn.aclient()
        if client is None:
            _METRICS.count(category, "bypass")
            return False
        started = time.perf_counter()
        try:
            await client.set(key, payload, ex=int(math.ceil(ttl if ttl else category_ttl(category))), nx=nx)
        except Exception as exc:  # noqa: BLE001
            self._conn.fail(category, "SET", exc)
            return False
        _METRICS.timed(category, "write", (time.perf_counter() - started) * 1000.0)
        _METRICS.count(category, "write")
        return True

    async def aget_or_compute(
        self, category: str, key: str, compute: Callable[[], Any], *,
        encode: Callable[[Any], tuple[Any, dict]], decode: Callable[[Any, dict], Any],
        cacheable: Optional[Callable[[Any], bool]] = None, ttl: Optional[float] = None,
    ) -> tuple[Any, str]:
        """`compute` is an async callable. Same contract as `get_or_compute` (minus the cross-worker lease)."""
        entry = await self.aget(category, key)
        if entry is not None:
            try:
                value = decode(entry.data, entry.meta)
            except Exception:  # noqa: BLE001
                value = None
            if value is not None:
                return value, "hit"
            _METRICS.count(category, "stale")

        pending = self._ainflight.get(key)
        if pending is not None:                         # same event loop => no lock needed between check and set
            try:
                encoded = await asyncio.shield(pending)
                value = decode(*encoded) if encoded else None
            except Exception:  # noqa: BLE001
                value = None
            if value is not None:
                _METRICS.count(category, "collapsed")
                return value, "collapsed"
            return await compute(), "miss"

        future: "asyncio.Future" = asyncio.get_running_loop().create_future()
        self._ainflight[key] = future
        encoded_result: Optional[tuple] = None
        try:
            started = time.perf_counter()
            value = await compute()
            took_ms = (time.perf_counter() - started) * 1000.0
            if cacheable is None or cacheable(value):
                try:
                    data, meta = encode(value)
                    meta = {**(meta or {}), "ms": round(took_ms, 2)}
                    await self.aput(category, key, data, meta, ttl=ttl)
                    encoded_result = (data, meta)
                except Exception:  # noqa: BLE001
                    _METRICS.count(category, "write_skipped")
            else:
                _METRICS.count(category, "write_skipped")
            return value, "miss"
        finally:
            self._ainflight.pop(key, None)
            if not future.done():
                future.set_result(encoded_result)

    # -- reporting -----------------------------------------------------------------------------------------

    def server_stats(self, max_age_s: float = 5.0) -> dict:
        """Redis-wide numbers (memory, evictions, keyspace hits). Cached briefly: INFO is not free."""
        at, cached = self._server_cache
        if cached and time.monotonic() - at < max_age_s:
            return cached
        client = self._conn.client()
        if client is None:
            return {}
        try:
            info = client.info()
            maxmem = int(info.get("maxmemory", 0) or 0)
            used = int(info.get("used_memory", 0) or 0)
            out = {
                "used_memory_bytes": used, "maxmemory_bytes": maxmem,
                "memory_used_pct": round(100.0 * used / maxmem, 1) if maxmem else None,
                "maxmemory_policy": info.get("maxmemory_policy"),
                "evicted_keys": int(info.get("evicted_keys", 0)), "expired_keys": int(info.get("expired_keys", 0)),
                "keyspace_hits": int(info.get("keyspace_hits", 0)), "keyspace_misses": int(info.get("keyspace_misses", 0)),
                "connected_clients": int(info.get("connected_clients", 0)),
            }
        except Exception as exc:  # noqa: BLE001
            self._conn.fail("server", "INFO", exc)
            return {}
        self._server_cache = (time.monotonic(), out)
        return out

    def snapshot(self) -> dict:
        snap = _METRICS.snapshot()
        for name in CATEGORIES:
            snap["categories"].setdefault(name, {})["enabled"] = category_enabled(name)
        return {
            "scope": "process",
            "configured": configured(), "available": self.available(),
            **snap,
            "redis": self.server_stats() if configured() else {},
            "notes": [
                "Counters are per worker process; the Redis block is global.",
                "avoided_model_calls and est_time_saved_ms are estimates taken from what the original computation recorded.",
            ],
        }

    def reset_for_tests(self) -> None:
        _METRICS.reset()
        self._conn.reset()
        with self._sf_lock:
            self._inflight.clear()
        self._ainflight.clear()
        self._server_cache = (0.0, {})


_service: Optional[CacheService] = None
_service_lock = threading.Lock()


def get_cache() -> CacheService:
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                _service = CacheService()
    return _service
