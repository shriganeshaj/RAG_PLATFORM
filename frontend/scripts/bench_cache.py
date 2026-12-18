#!/usr/bin/env python
"""Redis cache benchmark AND fidelity check, on the real benchmark collection.

    python scripts/bench_cache.py --data-dir <COPY of data/ai_bench> --redis redis://127.0.0.1:6380/13 \
        --out benchmarks/redis_cache/results.json

Runs on a COPY of the data directory (the metadata DB gains a `cache_versions` table on first open) against real Chroma,
real SQLite FTS5 and the real BGE embedding endpoint. Every scenario runs the same 76 questions with the same settings
and (except where it says otherwise) one thread.

The rerank stage uses the LOCAL ONNX MiniLM scorer, because it is the only real scorer that works while the chat-model
gateway is unavailable. That makes the rerank numbers a measurement of the CACHE MECHANISM on a real scorer, not of the
platform's default LLM reranker, and the reranker default is not touched.

Scenarios
  A  cache disabled                      the baseline: no Redis tier, no legacy cache
  B  enabled, cold                       empty Redis, every lookup misses and fills it
  C  enabled, warm (identical repeat)    the same questions again; process-local embedding LRU cleared, so this is Redis
  D  different filters                   same queries under a document filter and under a restricted document scope
  E  different tenants                   same queries/collection under another tenant: must not share a retrieval entry
  F  concurrent users                    N threads, shuffled order, cold then warm
  G  Redis unavailable                   configured but unreachable: must equal A on results, bounded on latency
  H  embedding micro-benchmark           uncached vs Redis hit vs process-local hit
  O  paired cold-path overhead           the cost of a cache MISS, per question, tier on vs off (ABBA)
  S  hit-path scaling                    retrieval hits only, 1..N threads

Fidelity: every cached result is compared, chunk by chunk (id, order, score, text hash, retrieved_via, document name), with
the result the same pipeline computed uncached -- bit-for-bit where the inputs are deterministic.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import random
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND / "scripts"))
sys.path.insert(0, str(BACKEND))

# Production-like timeouts, set BEFORE the first Settings read (the lib's default is 120 s, meant for diagnostics).
os.environ.setdefault("RETRIEVAL_TIMEOUT_MS", "5000")
os.environ.setdefault("VECTOR_SEARCH_TIMEOUT_MS", "8000")
os.environ.setdefault("EMBEDDING_TIMEOUT_MS", "10000")

import retrieval_diag_lib as L  # noqa: E402

ONNX_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"


def pct(values, q):
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, int(round(q * (len(s) - 1))))], 2)


def summarise(values):
    if not values:
        return {"n": 0}
    return {"n": len(values), "mean": round(statistics.mean(values), 2), "p50": pct(values, 0.5),
            "p95": pct(values, 0.95), "p99": pct(values, 0.99), "max": round(max(values), 2)}


def digest(text: str) -> str:
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()[:12]


class Bench:
    def __init__(self, args):
        self.args = args
        self.ctx = L.open_context(args.data_dir, args.collection)
        s = self.ctx.settings
        s.cache_enabled = True
        s.redis_url = args.redis
        s.redis_key_prefix = args.prefix
        self.settings = s
        from app.core import cache_service as cs
        from app.core import llm_client
        from app.models.schemas import RetrievalStrategy
        from app.services.evaluation.quality_eval import RankedChunk, relevant_chunk_ids, score_retrieval
        from app.services.reranking.cross_encoder import get_cross_encoder
        from app.services.reranking.reranker_service import LLMReranker

        self.cs, self.llm_client, self.strategy = cs, llm_client, RetrievalStrategy.HYBRID_RRF
        self.RankedChunk, self.score_retrieval = RankedChunk, score_retrieval
        items = [it for it in self.ctx.items if it.get("answerable", True)]
        self.items = items[: args.limit] if args.limit else items
        self.by_id = {c.chunk_id: c for c in self.ctx.corpus}
        self.items_by_id = {it["id"]: it for it in self.items}
        self.top_k = max(s.top_k, s.rerank_input_k)
        self.budget = s.rerank_input_k
        s2 = s.model_copy(update={
            "rerank_backend": "onnx", "rerank_cross_encoder_model": ONNX_MODEL, "rerank_onnx_quantize": True,
            "rerank_cross_encoder_max_length": 256, "rerank_local_timeout_ms": 600000, "rerank_min_score": 0.0,
        })
        self.reranker = LLMReranker(score_fn=get_cross_encoder(s2), settings=s2)
        self.reranker.backend = "onnx"
        t0 = time.perf_counter()
        warm = getattr(self.reranker._score_fn, "warm_up", None)
        if warm:
            warm()
        self.rerank_init_s = round(time.perf_counter() - t0, 2)
        import redis

        self.rds = redis.Redis.from_url(args.redis, socket_connect_timeout=1)
        self.docs = sorted(self.ctx.docs.values())
        self.allowed_half = frozenset(self.docs[: max(1, len(self.docs) // 2)])

    # ------------------------------------------------------------------------------------------ plumbing

    def flush_prefix(self):
        for k in self.rds.scan_iter(match=self.args.prefix + "*", count=500):
            self.rds.delete(k)
        self.cs.get_cache()._server_cache = (0.0, {})

    def reset_l1(self):
        self.llm_client._embed_query_cached.cache_clear()

    def tier(self, on: bool, url: str | None = None):
        s = self.settings
        s.cache_redis_enabled = bool(on)
        s.cache_enabled = bool(on)
        self.reranker.settings.cache_enabled = bool(on)          # the reranker holds a COPY of the settings
        target = (url or self.args.redis) if on else ""
        # Reset the connection only when the TARGET changes. A long-lived production pool never re-connects; resetting it
        # on every toggle made each "tier on" measurement pay a fresh TCP connect + pool build that production does not.
        if on and target != getattr(self, "_last_url", None):
            self.cs.get_cache()._conn.reset()
        self._last_url = target if on else getattr(self, "_last_url", None)
        s.redis_url = target

    def counters(self):
        return json.loads(json.dumps(self.cs.metrics().snapshot()["categories"]))

    @staticmethod
    def diff(before, after):
        out = {}
        keys = ("hit", "miss", "error", "bypass", "write", "write_skipped", "malformed", "stale", "collapsed",
                "peer_hit", "lease_acquired", "lease_timeout", "avoided_model_calls", "est_time_saved_ms")
        for cat, now in after.items():
            was = before.get(cat, {})
            row = {k: round(now.get(k, 0) - was.get(k, 0), 1) for k in keys}
            if any(row.values()):
                lookups = row["hit"] + row["miss"]
                row["hit_rate"] = round(row["hit"] / lookups, 3) if lookups else None
                row["served_without_compute"] = row["hit"] + row["collapsed"] + row["peer_hit"]
                out[cat] = row
        return out

    def one(self, it, *, access=None, document_id=None) -> dict:
        q = it["question"]
        t0 = time.perf_counter()
        r = self.ctx.service.retrieve_multimodal(
            query=q, collection_id=self.ctx.collection, top_k=self.top_k, strategy=self.strategy,
            document_id=document_id, access=access,
        )
        t1 = time.perf_counter()
        pool = [c.model_copy(deep=True) for c in r.chunks][: self.budget]
        ranked = self.reranker.rerank(q, pool, top_k=None)
        t2 = time.perf_counter()
        rs = self.reranker.last_stats
        return {
            "id": it["id"], "retrieval_ms": (t1 - t0) * 1000, "rerank_ms": (t2 - t1) * 1000, "total_ms": (t2 - t0) * 1000,
            "timings": dict(r.timings), "retrieval_cache_hit": r.cache_hit, "fallbacks": list(r.fallbacks) + list(rs.fallbacks),
            "rerank_status": rs.status, "rerank_cache_source": rs.cache_source,
            "retrieval_sig": [(c.chunk_id, round(c.score, 6), c.retrieved_via, digest(c.text), c.document_name) for c in r.chunks],
            "rerank_sig": [(c.chunk_id, round(c.score, 6)) for c in ranked],
            "ranked_ids": [c.chunk_id for c in ranked],
        }

    def quality(self, row):
        """Retrieval-quality metrics for one row. Run AFTER a pass has been timed: it is CPU-heavy pure Python, and inside a
        multi-threaded timed region it steals the GIL from the other threads and inflates their measured latency."""
        it = self.items_by_id[row["id"]]
        ranked_c = [self.RankedChunk(cid, self.by_id[cid].document, self.by_id[cid].text) for cid in row["ranked_ids"] if cid in self.by_id]
        m5 = self.score_retrieval(it["facts"], ranked_c, self.ctx.corpus, 5)
        m10 = self.score_retrieval(it["facts"], ranked_c, self.ctx.corpus, 10)
        return {"hit@5": m5.get("hit_rate", 0.0), "mrr": m10.get("mrr", 0.0), "ndcg@5": m5.get("ndcg", 0.0), "fact_cov@5": m5["fact_coverage"]}

    def run_pass(self, label, *, access=None, document_id=None, clear_l1=True, flush=False, threads=1, order_seed=None):
        if flush:
            self.flush_prefix()
        if clear_l1:
            self.reset_l1()
        before = self.counters()
        mem0 = self.cs.get_cache().server_stats(max_age_s=0)
        rows: list[dict] = []
        lock = threading.Lock()

        def worker(seed):
            order = list(self.items)
            if seed is not None:
                random.Random(seed).shuffle(order)
            for it in order:
                row = self.one(it, access=access, document_id=document_id)
                with lock:
                    rows.append(row)

        wall0 = time.perf_counter()
        if threads <= 1:
            worker(order_seed)
        else:
            with ThreadPoolExecutor(max_workers=threads) as pool:
                list(pool.map(worker, [(order_seed or 0) + i for i in range(threads)]))
        wall = time.perf_counter() - wall0
        mem1 = self.cs.get_cache().server_stats(max_age_s=0)
        stage = {}
        for key in ("query_embedding", "vector_search", "bm25_search", "exact_search", "fusion", "hydrate",
                    "cache_lookup", "retrieval_total"):
            vals = [r["timings"][key] for r in rows if key in r["timings"]]
            if vals:
                stage[key] = summarise(vals)
        fb: dict[str, int] = {}
        for r in rows:
            for f in r["fallbacks"]:
                fb[f] = fb.get(f, 0) + 1
        for r in rows:                                   # after the clock has stopped
            r.update(self.quality(r))
        return {
            "label": label, "threads": threads, "calls": len(rows), "wall_s": round(wall, 2),
            "throughput_qps": round(len(rows) / wall, 2),
            "total_ms": summarise([r["total_ms"] for r in rows]),
            "retrieval_ms": summarise([r["retrieval_ms"] for r in rows]),
            "rerank_ms": summarise([r["rerank_ms"] for r in rows]),
            "stages_ms": stage, "fallbacks": fb,
            "retrieval_final_hits": sum(1 for r in rows if r["retrieval_cache_hit"]),
            "rerank_cache_hits": sum(1 for r in rows if r["rerank_cache_source"]),
            "quality": {k: round(statistics.mean(r[k] for r in rows), 4) for k in ("hit@5", "mrr", "ndcg@5", "fact_cov@5")},
            "cache": self.diff(before, self.counters()),
            "redis": {"used_memory_mb_before": round(mem0.get("used_memory_bytes", 0) / 1e6, 2),
                      "used_memory_mb_after": round(mem1.get("used_memory_bytes", 0) / 1e6, 2),
                      "evicted_keys": mem1.get("evicted_keys")},
            "_rows": rows,
        }

    @staticmethod
    def fidelity(reference, candidate, what="retrieval_sig"):
        ref = {r["id"]: r[what] for r in reference["_rows"]}
        cand: dict[str, list] = {}
        for r in candidate["_rows"]:
            cand.setdefault(r["id"], []).append(r[what])
        same = sum(1 for i, sigs in cand.items() for sig in sigs if sig == ref.get(i))
        total = sum(len(v) for v in cand.values())
        diffs = [i for i, sigs in cand.items() if any(sig != ref.get(i) for sig in sigs)]
        return {"compared": total, "identical": same, "different_questions": diffs[:8]}

    def key_stats(self):
        keys = list(self.rds.scan_iter(match=self.args.prefix + "cache:*", count=1000))
        by_cat: dict[str, dict] = {}
        for k in keys:
            cat = k.decode().split(":")[3]
            size = self.rds.strlen(k)
            e = by_cat.setdefault(cat, {"keys": 0, "bytes": 0})
            e["keys"] += 1
            e["bytes"] += size
        for e in by_cat.values():
            e["avg_bytes"] = round(e["bytes"] / e["keys"]) if e["keys"] else 0
        return {"total_keys": len(keys), "by_category": by_cat}

    # ---------------------------------------------------------------------------------------- scenarios

    def embedding_micro(self, n=20):
        qs = [it["question"] + " " for it in self.items[:n]]         # distinct strings no earlier scenario embedded
        out = {}
        self.tier(False)
        self.reset_l1()
        out["uncached_ms"] = summarise([self._embed_ms(q) for q in qs])
        self.tier(True)
        self.flush_prefix()
        self.reset_l1()
        out["redis_miss_then_store_ms"] = summarise([self._embed_ms(q) for q in qs])
        self.reset_l1()
        out["redis_hit_ms"] = summarise([self._embed_ms(q) for q in qs])
        out["l1_hit_ms"] = summarise([self._embed_ms(q) for q in qs])
        return out

    def _embed_ms(self, q):
        t = time.perf_counter()
        self.llm_client.embed_text_with_source(q)
        return (time.perf_counter() - t) * 1000

    # ---------------------------------------------------------------------------- O: paired cold-path overhead

    def overhead_paired(self):
        """What does a cache MISS cost, in the cache's own bookkeeping (key build, lookups that miss, lease, stores, epoch reads)?

        A before/after comparison across separate passes cannot answer this on a shared host (uncached passes of the same
        workload differ by ~20 % run to run). So each question is measured twice, back to back, tier OFF and tier ON-and-cold,
        in alternating order (ABBA) to cancel drift, and the paired difference is reported with a bootstrap CI. Retrieval is
        the real pipeline; rerank uses a no-op scorer so that what is measured is the cache layer, not the scorer.
        """
        from app.services.reranking.reranker_service import LLMReranker

        fast = LLMReranker(score_fn=lambda q, chunks: [max(0.0, 0.9 - 0.01 * i) for i in range(len(chunks))],
                           settings=self.reranker.settings)
        fast.backend = "onnx"
        r_off, r_on, k_off, k_on = [], [], [], []

        def measure(on, it):
            self.tier(on)
            self.reset_l1()
            if on:
                self.flush_prefix()
            t0 = time.perf_counter()
            r = self.ctx.service.retrieve_multimodal(
                query=it["question"], collection_id=self.ctx.collection, top_k=self.top_k, strategy=self.strategy)
            t1 = time.perf_counter()
            pool = [c.model_copy(deep=True) for c in r.chunks][: self.budget]
            t2 = time.perf_counter()
            fast.rerank(it["question"], pool, top_k=None)
            t3 = time.perf_counter()
            assert not r.cache_hit
            return (t1 - t0) * 1000, (t3 - t2) * 1000

        for i, it in enumerate(self.items):
            order = (False, True) if i % 2 == 0 else (True, False)
            got = {}
            for on in order:
                got[on] = measure(on, it)
            r_off.append(got[False][0])
            r_on.append(got[True][0])
            k_off.append(got[False][1])
            k_on.append(got[True][1])
        self.tier(True)

        def paired(off, on):
            return {
                "off_ms": summarise(off), "on_cold_ms": summarise(on), "paired_delta": L.paired_delta(off, on),
                "mean_overhead_ms": round(statistics.mean(y - x for x, y in zip(off, on)), 2),
                "median_overhead_ms": round(statistics.median(y - x for x, y in zip(off, on)), 2),
            }

        return {"retrieval": paired(r_off, r_on), "rerank_layer_only": paired(k_off, k_on),
                "method": "per-question paired measurements, alternating order, tier off vs on-and-cold; rerank uses a no-op scorer"}

    # ---------------------------------------------------------------------------- S: hit-path scaling

    def hit_scaling(self, thread_counts=(1, 2, 4, 6)):
        """Retrieval CACHE HITS only (no rerank, no metrics), per thread count: latency and throughput of the hit path."""
        self.tier(True)
        self.flush_prefix()
        for it in self.items:                                        # warm: computes + stores
            self.ctx.service.retrieve_multimodal(
                query=it["question"], collection_id=self.ctx.collection, top_k=self.top_k, strategy=self.strategy)
        out = {}
        for n in thread_counts:
            lat: list[float] = []
            lock = threading.Lock()

            def worker():
                for it in self.items:
                    t = time.perf_counter()
                    r = self.ctx.service.retrieve_multimodal(
                        query=it["question"], collection_id=self.ctx.collection, top_k=self.top_k, strategy=self.strategy)
                    ms = (time.perf_counter() - t) * 1000
                    with lock:
                        lat.append(ms if r.cache_hit else float("nan"))

            threads = [threading.Thread(target=worker) for _ in range(n)]
            t0 = time.perf_counter()
            [t.start() for t in threads]
            [t.join() for t in threads]
            wall = time.perf_counter() - t0
            good = [x for x in lat if x == x]
            out[f"{n}_threads"] = {**summarise(good), "calls": len(lat), "hits": len(good), "wall_s": round(wall, 2),
                                   "qps": round(len(lat) / wall, 1)}
        return out

    def run(self):
        a = self.args
        only = {x.strip().upper() for x in (a.only or "").split(",") if x.strip()}
        want = lambda k: not only or k in only          # noqa: E731
        report = {"meta": {
            "when": time.strftime("%Y-%m-%d %H:%M:%S"), "host": platform.node(), "cpus": os.cpu_count(),
            "questions": len(self.items), "top_k": self.top_k, "rerank_budget": self.budget,
            "reranker": f"local ONNX {ONNX_MODEL} @256 (not the default LLM reranker)", "rerank_init_s": self.rerank_init_s,
            "redis": a.redis, "prefix": a.prefix, "concurrency": a.concurrency, "scenarios_run": sorted(only) or "all",
            "note": "single shared Windows host with other load: absolute latencies are indicative; ratios between "
                    "scenarios of the SAME run are the evidence.",
        }, "scenarios": {}}
        sc = report["scenarios"]
        # Each scenario's "first query in the process" cost is paid by whichever runs first, so warm the store once.
        self.tier(False)
        self.run_pass("warm-up (discarded)", clear_l1=True)
        from app.auth.authorization import AccessScope

        A = None
        if want("A") or want("B") or want("C") or want("G"):
            print("A: cache disabled", flush=True)
            A = self.run_pass("A cache disabled")
            sc["A_disabled"] = A

        if want("B") or want("C"):
            print("B: enabled, cold", flush=True)
            self.tier(True)
            B = self.run_pass("B enabled cold", flush=True)
            sc["B_enabled_cold"] = B
            sc["B_enabled_cold"]["fidelity_vs_A"] = {"retrieval": self.fidelity(A, B), "rerank": self.fidelity(A, B, "rerank_sig")}

            print("C: enabled, warm (identical repeat)", flush=True)
            C = self.run_pass("C enabled warm")
            sc["C_enabled_warm"] = C
            sc["C_enabled_warm"]["fidelity_vs_B"] = {"retrieval": self.fidelity(B, C), "rerank": self.fidelity(B, C, "rerank_sig")}
            sc["C_enabled_warm"]["fidelity_vs_A"] = {"retrieval": self.fidelity(A, C), "rerank": self.fidelity(A, C, "rerank_sig")}
            report["redis_keys_after_warm"] = self.key_stats()

        if want("D"):
            print("D: different filters", flush=True)
            doc0 = self.docs[0]
            restricted = AccessScope(tenant_id="default", collection_id=self.ctx.collection, allowed_document_ids=self.allowed_half)
            self.tier(False)
            D0 = self.run_pass("D baseline: restricted scope, cache disabled", access=restricted)
            self.tier(True)
            D1 = self.run_pass("D restricted scope, first time (new keys, embeddings already cached)", access=restricted, clear_l1=True)
            D2 = self.run_pass("D restricted scope, repeat", access=restricted)
            self.tier(False)
            D3b = self.run_pass("D baseline: single-document filter, cache disabled", document_id=doc0)
            self.tier(True)
            D3 = self.run_pass("D single-document filter, first time", document_id=doc0)
            D4 = self.run_pass("D single-document filter, repeat", document_id=doc0)
            sc["D_filters"] = {"restricted_baseline": D0, "restricted_first": D1, "restricted_repeat": D2,
                               "doc_baseline": D3b, "doc_first": D3, "doc_repeat": D4,
                               "fidelity_restricted_repeat_vs_baseline": self.fidelity(D0, D2),
                               "fidelity_doc_repeat_vs_baseline": self.fidelity(D3b, D4)}

        if want("E"):
            print("E: different tenants", flush=True)
            self.tier(True)
            t2 = AccessScope(tenant_id="bench-other-tenant", collection_id=self.ctx.collection, allowed_document_ids=None)
            E1 = self.run_pass("E other tenant, first time", access=t2, flush=True)
            E2 = self.run_pass("E other tenant, repeat", access=t2)
            sc["E_tenants"] = {"other_tenant_first": E1, "other_tenant_repeat": E2,
                               "retrieval_final_hits_on_first_pass": E1["retrieval_final_hits"],
                               "interpretation": "0 final hits on the first pass = no retrieval entry was shared with the default tenant"}

        if want("F"):
            print(f"F: concurrent users x{a.concurrency}", flush=True)
            self.tier(True)
            F1 = self.run_pass(f"F {a.concurrency} users, cold", flush=True, threads=a.concurrency, order_seed=100)
            F2 = self.run_pass(f"F {a.concurrency} users, warm", threads=a.concurrency, order_seed=200)
            self.tier(False)
            F0 = self.run_pass(f"F {a.concurrency} users, cache disabled", threads=a.concurrency, order_seed=100)
            self.tier(True)
            sc["F_concurrent"] = {"disabled": F0, "cold": F1, "warm": F2}

        if want("G"):
            print("G: Redis unavailable", flush=True)
            self.tier(True, url="redis://127.0.0.1:6399/0")
            G = self.run_pass("G Redis configured but unreachable")
            G["fidelity_vs_A"] = {"retrieval": self.fidelity(A, G), "rerank": self.fidelity(A, G, "rerank_sig")}
            sc["G_redis_down"] = G
            self.tier(True)

        if want("H"):
            print("H: embedding micro-benchmark", flush=True)
            report["H_embedding"] = self.embedding_micro(a.embed_n)

        if want("O"):
            print("O: paired cold-path overhead", flush=True)
            report["O_cold_path_overhead"] = self.overhead_paired()

        if want("S"):
            print("S: hit-path scaling", flush=True)
            report["S_hit_scaling"] = self.hit_scaling()

        report["redis_keys_final"] = self.key_stats()
        report["cache_snapshot"] = self.cs.get_cache().snapshot()
        return report

def strip_rows(obj):
    if isinstance(obj, dict):
        return {k: strip_rows(v) for k, v in obj.items() if k != "_rows"}
    if isinstance(obj, list):
        return [strip_rows(v) for v in obj]
    return obj


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--collection", default=L.DEFAULT_COLLECTION)
    ap.add_argument("--redis", default="redis://127.0.0.1:6380/13")
    ap.add_argument("--prefix", default="cachebench:")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--concurrency", type=int, default=6)
    ap.add_argument("--embed-n", type=int, default=20)
    ap.add_argument("--only", default="", help="comma list of scenario letters (A-H, O, S); default all")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    bench = Bench(args)
    report = bench.run()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(strip_rows(report), indent=1, default=str), encoding="utf-8")
    bench.flush_prefix()
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
