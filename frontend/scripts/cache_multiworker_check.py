#!/usr/bin/env python
"""LIVE multi-worker check of the Redis cache tier.

    python scripts/cache_multiworker_check.py --data-dir <COPY of data/ai_bench> --out benchmarks/redis_cache/live_multiworker.json

Starts the REAL application (N uvicorn workers) on a COPY of the benchmark data, with the real BGE embedding endpoint, real
Chroma + SQLite, the local ONNX scorer for reranking, and a MOCK chat model (the real gateway is unavailable, and these checks do
not need generation). Then drives it over HTTP exactly as the UI does and reads each request's trace.

  L1  entries written by one worker are hit by the others          (fresh connection per request -> spread over workers)
  L2  deleting a document invalidates every worker at once         (no worker serves the deleted document's chunks)
  L3  a Redis outage in the middle of a run never fails a request  (the instance is shut down, then restarted)

Nothing here is a statement about answer quality or about the real chat model: LLM-dependent behaviour is BLOCKED/NOT RUN.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mw_harness as H  # noqa: E402

BACKEND = H.BACKEND
MEMURAI = r"C:\Program Files\Memurai\memurai.exe"


def ask(base: str, query: str, collection: str) -> dict:
    """One streamed chat on a FRESH connection (so successive calls land on different workers)."""
    t0 = time.perf_counter()
    out: dict = {"ok": False}
    try:
        with httpx.Client(timeout=120) as client:
            with client.stream("POST", base + "/api/chat/stream", json={"query": query, "collection_id": collection, "answer_style": "brief"}) as resp:
                out["status"] = resp.status_code
                event = None
                for line in resp.iter_lines():
                    if line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        data = json.loads(line[5:])
                        if event == "meta":
                            out["trace_id"] = data.get("trace_id")
                        elif event == "done":
                            out["done"] = True
                        elif event == "error":
                            out["error"] = str(data)[:160]
        out["ok"] = bool(out.get("done")) and "error" not in out
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {str(exc)[:100]}"
    out["ms"] = round((time.perf_counter() - t0) * 1000)
    return out


def trace(base: str, trace_id: str) -> dict:
    """What the retrieval and rerank spans say about the cache, for one request."""
    for _ in range(40):
        r = httpx.get(f"{base}/api/traces/{trace_id}", timeout=15)
        spans = (r.json().get("spans") or {}) if r.status_code == 200 else {}
        if "retrieval" in spans and "rerank" in spans:
            break
        time.sleep(0.25)
    ret = (spans.get("retrieval") or {}).get("data") or {}
    rr = (spans.get("rerank") or {}).get("data") or {}
    return {
        "retrieval_cache_hit": bool(ret.get("cache_hit")), "retrieval_cache_final": (ret.get("counts") or {}).get("cache_final"),
        "rerank_cache_hit": bool(rr.get("cache_hit")), "rerank_cache_source": rr.get("cache_source"),
        "rerank_status": rr.get("status"), "fallbacks": ret.get("fallbacks") or [],
        "chunk_ids": ret.get("chunk_ids") or [], "post_order": rr.get("post_order") or [],
    }


def doc_of(db: Path, chunk_ids: list[str]) -> dict[str, str]:
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        return {cid: (con.execute("SELECT document_id FROM document_nodes WHERE node_id = ?", (cid,)).fetchone() or ("?",))[0] for cid in chunk_ids}
    finally:
        con.close()


def burst(base, query, collection, n, concurrency):
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        asked = list(pool.map(lambda _i: ask(base, query, collection), range(n)))
    return [{**a, **(trace(base, a["trace_id"]) if a.get("trace_id") else {})} for a in asked]


def summarise(rows):
    ok = [r for r in rows if r.get("ok")]
    ms = sorted(r["ms"] for r in ok)
    return {"requests": len(rows), "ok": len(ok), "failed": len(rows) - len(ok),
            "retrieval_hits": sum(1 for r in ok if r.get("retrieval_cache_hit")),
            "rerank_hits": sum(1 for r in ok if r.get("rerank_cache_hit")),
            # WHERE a served-from-cache answer came from: "hit"/"peer" = Redis; "collapsed" = shared in-process with a
            # concurrent identical request (needs no Redis); "miss"/None = computed.
            "rerank_sources": {str(k): sum(1 for r in ok if r.get("rerank_cache_source") == k) for k in {r.get("rerank_cache_source") for r in ok}},
            "retrieval_sources": {str(k): sum(1 for r in ok if r.get("retrieval_cache_final") == k) for k in {r.get("retrieval_cache_final") for r in ok}},
            "served_by_redis": sum(1 for r in ok if r.get("rerank_cache_source") in ("hit", "peer") or r.get("retrieval_cache_final") in ("hit", "peer")),
            "p50_ms": ms[len(ms) // 2] if ms else None, "max_ms": ms[-1] if ms else None,
            "errors": [r["error"] for r in rows if r.get("error")][:3]}


def start_redis(port: int, workdir: Path) -> subprocess.Popen:
    workdir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([MEMURAI, "--port", str(port), "--bind", "127.0.0.1", "--maxmemory", "256mb", "--maxmemory-policy",
                             "volatile-lru", "--appendonly", "no", "--save", "", "--dir", str(workdir)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    import redis

    for _ in range(40):
        try:
            redis.Redis(port=port, socket_connect_timeout=0.3).ping()
            return proc
        except Exception:  # noqa: BLE001
            time.sleep(0.25)
    raise RuntimeError("redis did not start")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--collection", default="coll_b41fdf7d552a")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--redis-port", type=int, default=6380)
    args = ap.parse_args()

    items = json.loads((BACKEND / "benchmarks" / "ai_collection" / "items.json").read_text(encoding="utf-8"))
    items = items["items"] if isinstance(items, dict) and "items" in items else items
    question = next(i["question"] for i in items if i.get("answerable", True))

    import redis

    real_embedding = ""
    sys.path.insert(0, str(BACKEND))
    from app.core.config import Settings

    real_embedding = Settings().embedding_url
    env = {
        "EMBEDDING_URL": real_embedding, "CACHE_ENABLED": "true", "RERANK_BACKEND": "onnx",
        "RERANK_CROSS_ENCODER_MODEL": "cross-encoder/ms-marco-MiniLM-L-6-v2", "RERANK_CROSS_ENCODER_MAX_LENGTH": "256",
        "RERANK_LOCAL_TIMEOUT_MS": "60000", "RERANKING_ENABLED": "true", "QUERY_REWRITING_ENABLED": "false",
        "SPELL_CORRECTION_ENABLED": "false", "RETRIEVAL_ROUTING_ENABLED": "false", "QUERY_CLASSIFICATION_ENABLED": "false",
        "CLAIM_VERIFICATION_ENABLED": "false", "FOLLOWUP_SUGGESTIONS_ENABLED": "false", "WORKFLOW_BACKEND": "linear",
        "RETRIEVAL_TIMEOUT_MS": "15000", "VECTOR_SEARCH_TIMEOUT_MS": "15000", "EMBEDDING_TIMEOUT_MS": "15000",
    }
    results: dict = {"meta": {"when": time.strftime("%Y-%m-%d %H:%M:%S"), "workers": args.workers,
                              "chat_model": "MOCK (real gateway unavailable)", "embedding": "real BGE endpoint",
                              "reranker": "local ONNX MiniLM (not the default LLM reranker)", "question": question},
                     "checks": []}

    def check(name, passed, **detail):
        results["checks"].append({"name": name, "status": "PASS" if passed else "FAIL", **detail})
        print(f"{'PASS' if passed else 'FAIL'}  {name}  {json.dumps(detail, default=str)[:300]}", flush=True)

    stack = H.Stack(args.data_dir, workers=args.workers, redis=True, env=env, collection=args.collection)
    try:
        base, db = stack.base, Path(args.data_dir) / "metadata.db"
        print(f"stack up: {base}, {args.workers} workers, prefix {stack.prefix}", flush=True)
        ask(base, "warm the process", args.collection)                                  # absorbs first-request costs

        # ---------------------------------------------------------------- L1
        first = burst(base, question, args.collection, 1, 1)[0]
        check("L1a first request computes (retrieval miss)", first.get("ok") and not first["retrieval_cache_hit"], ms=first["ms"], trace=first.get("retrieval_cache_final"))
        rows = burst(base, question, args.collection, 12, 3)
        s = summarise(rows)
        same = len({tuple(r.get("post_order") or []) for r in rows if r.get("ok")}) == 1
        check("L1b the next 12 requests, on fresh connections, are all served from the cache", s["ok"] == 12 and s["retrieval_hits"] == 12 and s["rerank_hits"] == 12 and same, **s, identical_ranking=same)
        results["L1"] = {"first": {k: first.get(k) for k in ("ms", "retrieval_cache_hit", "rerank_cache_hit")}, "warm": s}

        # ---------------------------------------------------------------- L2
        top = rows[0]["post_order"][:5] or rows[0]["chunk_ids"][:5]
        owner = doc_of(db, top)
        victim = next(iter(owner.values()))
        victim_chunks = {c for c, d in doc_of(db, rows[0]["chunk_ids"]).items() if d == victim}
        d = httpx.delete(f"{base}/api/documents/{victim}", timeout=60)
        check("L2a document deleted through the API", d.status_code in (200, 204), status=d.status_code, victim_chunks_in_ranking=len(victim_chunks))
        after = burst(base, question, args.collection, 12, 3)
        served_victim = [r for r in after if r.get("ok") and victim_chunks & set(r.get("chunk_ids") or [])]
        sa = summarise(after)
        check("L2b no worker serves the deleted document's chunks after the delete", sa["ok"] == 12 and not served_victim, **sa, served_deleted=len(served_victim))
        check("L2c the new ranking is itself cached and consistent", len({tuple(r.get("post_order") or []) for r in after if r.get("ok")}) == 1 and sa["retrieval_hits"] >= 10, hits=sa["retrieval_hits"])
        results["L2"] = {"victim_document": victim, "after_delete": sa}

        # ---------------------------------------------------------------- L3
        before_outage = summarise(burst(base, question, args.collection, 6, 3))
        r = redis.Redis(port=args.redis_port, socket_connect_timeout=1)
        try:
            r.shutdown(nosave=True)
        except Exception:  # noqa: BLE001 -- the connection drops as the server exits
            pass
        time.sleep(1.0)
        down = burst(base, question, args.collection, 8, 4)
        sd = summarise(down)
        check("L3a Redis shut down mid-run: every request still succeeds", sd["failed"] == 0 and sd["ok"] == 8, **sd)
        check("L3b ...and none of them was served by Redis (sharing with a concurrent identical request in the same worker is not Redis)",
              sd["served_by_redis"] == 0, rerank_sources=sd["rerank_sources"], retrieval_sources=sd["retrieval_sources"])
        redis_proc = start_redis(args.redis_port, args.data_dir.parent / "redis_restart")
        time.sleep(6.5)                                                                  # past the breaker cooldown
        back = burst(base, question, args.collection, 1, 1) + burst(base, question, args.collection, 8, 3)
        sb = summarise(back)
        check("L3c Redis restarted: caching resumes without a restart of the app", sb["failed"] == 0 and sb["retrieval_hits"] >= 7, **sb)
        results["L3"] = {"before_outage": before_outage, "during_outage": sd, "after_restart": sb,
                         "redis_restarted_pid": redis_proc.pid}                          # left running for whatever runs next
        results["health_cache_tier"] = httpx.get(base + "/api/health", timeout=15).json().get("cache_tier")
    finally:
        stack.stop()
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")
        print("wrote", args.out)
    return 0 if all(c["status"] == "PASS" for c in results["checks"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
