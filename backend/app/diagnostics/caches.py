"""Cache and Redis read model.

Two honest limits are part of the output, not footnotes:

  * every counter here is per PROCESS (each uvicorn worker has its own LRU/TTL caches and its own
    Redis connection). The payload says `scope: "process"` and names the worker, so a dashboard behind
    several workers shows one worker's view rather than pretending it is global;
  * "hit rate" is not "work avoided". `avoided_work` joins hit rate with the measured latency of hits vs
    misses from the stage records (which ARE shared across workers), so a cache with a high hit rate and
    no latency gain is visible as exactly that.
"""
from __future__ import annotations

import time
from typing import Any, Optional

from app.core.logger import get_logger
from app.diagnostics.queries import stage_split

logger = get_logger(__name__)


def _layer(name: str, kind: str, hits: int, misses: int, **extra: Any) -> dict:
    total = hits + misses
    return {"name": name, "kind": kind, "hits": hits, "misses": misses,
            "lookups": total, "hit_rate": round(hits / total, 4) if total else None, **extra}


def process_snapshot() -> dict:
    from app.core import redis_client
    from app.diagnostics.recorder import worker_id

    layers: list[dict] = []
    try:
        from app.services.retrieval.retrieval_cache import get_caches

        c = get_caches().stats()
        for key in ("retrieval", "rerank"):
            s = c[key]
            layers.append(_layer(key, "in_process_ttl", s["hits"], s["misses"], size=s["size"],
                                 evictions=s["evictions"], expirations=s["expirations"], enabled=c["enabled"]))
    except Exception:  # noqa: BLE001
        logger.debug("retrieval cache stats unavailable", exc_info=True)
    try:
        from app.core.llm_client import _embed_query_cached

        info = _embed_query_cached.cache_info()
        layers.append(_layer("query_embedding", "in_process_lru", info.hits, info.misses, size=info.currsize, capacity=info.maxsize))
    except Exception:  # noqa: BLE001
        pass
    try:
        from app.services.evaluation.evaluation_service import get_judge_cache

        jc = get_judge_cache()
        layers.append(_layer("evaluation_judge", "in_process_ttl", jc.hits, jc.misses))
    except Exception:  # noqa: BLE001
        pass
    cache_tier: dict = {}
    try:
        from app.core.cache_service import get_cache

        cache_tier = get_cache().snapshot()
        for name, c in cache_tier["categories"].items():
            if any(c.get(k) for k in ("hit", "miss", "bypass", "error", "collapsed", "peer_hit")):
                layers.append(_layer(
                    f"redis_cache:{name}", "redis_tier", c["hit"], c["miss"], bypass=c["bypass"], errors=c["error"],
                    collapsed=c["collapsed"], peer_hit=c["peer_hit"], stale=c["stale"], malformed=c["malformed"],
                    served_without_compute=c["served_without_compute"],
                    avoided_model_calls_est=c["avoided_model_calls"], time_saved_ms_est=c["est_time_saved_ms"],
                    lookup_p95_ms=c["lookup_p95_ms"], write_p95_ms=c["write_p95_ms"], enabled=c.get("enabled"),
                ))
    except Exception:  # noqa: BLE001
        logger.debug("redis cache tier stats unavailable", exc_info=True)
    ledger_hits: dict = {}
    try:
        from app.core.llm_ledger import get_ledger

        ledger_hits = get_ledger().snapshot().get("cache_hits", {})
    except Exception:  # noqa: BLE001
        pass

    configured = False
    reachable: Optional[bool] = None
    ping_ms: Optional[float] = None
    try:
        from app.core.config import get_settings

        configured = bool(getattr(get_settings(), "redis_url", "") or "")
        if configured:
            t0 = time.perf_counter()
            reachable = bool(redis_client.safely(lambda r: r.ping(), default=False))
            ping_ms = round((time.perf_counter() - t0) * 1000, 3)
    except Exception:  # noqa: BLE001
        pass
    snap = redis_client.stats().snapshot()        # after the ping, so this very probe is part of what is reported
    lookups = snap["lookups"]
    for kind, e in lookups.items():
        layers.append(_layer(f"redis:{kind}", "redis", e["hits"], e["misses"]))
    return {
        "scope": "process", "worker_id": worker_id(), "layers": layers,
        "model_call_cache_hits": ledger_hits,
        # The Redis cache tier (app/core/cache_service.py): per-category hit/miss/bypass/error, lookup and write latency,
        # invalidations, and Redis-wide memory / evictions. avoided_* and *_saved_* figures are ESTIMATES.
        "cache_tier": cache_tier,
        "redis": {"configured": configured, "reachable": reachable, "ping_ms": ping_ms,
                  "since": snap["since"], "ops": snap["ops"], "lookups": lookups},
        "limits": ["Counters are per worker process; with several workers each reports its own.",
                   "Redis hit/miss is recorded only where a caller states it (the LLM response cache); "
                   "other Redis use (rate limiting, stop flags, leases) is counted as operations, not hits."],
    }


def avoided_work(rows: list[dict], stages: tuple[str, ...] = ("retrieval", "dense_retrieval", "reranking", "evaluation")) -> list[dict]:
    """For each cached stage: hit rate AND what a hit actually saved (median duration, hit vs miss)."""
    out = []
    for stage in stages:
        sp = stage_split(rows, stage)
        hit, miss = sp["cache_hit"], sp["cache_miss"]
        known = hit["n"] + miss["n"]
        if not known:
            continue
        saved = None
        if hit["p50"] is not None and miss["p50"] is not None:
            saved = round(miss["p50"] - hit["p50"], 2)
        out.append({
            "stage": stage, "lookups": known, "hit_rate": round(hit["n"] / known, 4),
            "hit_p50_ms": hit["p50"], "miss_p50_ms": miss["p50"], "median_saved_ms": saved,
            "hit_n": hit["n"], "miss_n": miss["n"],
            "reading": ("not enough hits and misses to compare" if min(hit["n"], miss["n"]) < 5 else
                        ("hits are not faster than misses" if saved is not None and saved <= 0 else "hits are faster")),
        })
    return out
