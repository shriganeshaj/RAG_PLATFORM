"""
CLI: single-request retrieval latency on an ingested BEIR corpus, split by stage.

Queries run ONE AT A TIME (what a single user request costs), each with a cold
query-embedding cache, so the embedding round-trip is always included. Stage
timings come from RetrievalService's own telemetry (`timings_ms`).

Usage (from backend/, after `run_beir_benchmark.py ingest`):
    python scripts/run_beir_latency.py --dataset scifact --queries 150
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_beir_benchmark import BEIR_DIR, _isolate, _load  # noqa: E402


def _pct(values, p):
    s = sorted(values)
    return s[min(len(s) - 1, max(0, math.ceil(p / 100 * len(s)) - 1))] if s else 0.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", required=True, choices=["scifact", "nfcorpus"])
    ap.add_argument("--queries", type=int, default=150)
    ap.add_argument("--strategy", default="hybrid_rrf")
    args = ap.parse_args()
    _isolate(args.dataset)
    from app.api.deps import get_retrieval_service
    from app.core import llm_client
    from app.models.schemas import RetrievalStrategy
    from app.services.retrieval.retrieval_cache import reset_caches

    _, queries, qrels = _load(args.dataset)
    test_ids = sorted(set(qrels.iloc[:, 0].astype(str)))
    qtext = dict(zip(queries["_id"].astype(str), queries["text"]))
    qids = [q for q in test_ids if q in qtext][: args.queries]
    svc = get_retrieval_service()
    strategy = RetrievalStrategy(args.strategy)
    svc.retrieve_multimodal(query="warm up", collection_id=f"beir_{args.dataset}", top_k=10, strategy=strategy)

    rows = []
    for qid in qids:
        reset_caches()
        llm_client._embed_query_cached.cache_clear()
        t0 = time.perf_counter()
        res = svc.retrieve_multimodal(query=qtext[qid], collection_id=f"beir_{args.dataset}",
                                      top_k=10, strategy=strategy)
        wall = (time.perf_counter() - t0) * 1000
        t = res.timings
        rows.append({"wall_ms": wall, "embed_ms": t.get("query_embedding", 0.0),
                     "vector_ms": t.get("vector_search", 0.0), "bm25_ms": t.get("bm25_search", 0.0)})

    def stat(key):
        v = [r[key] for r in rows]
        return {"p50": round(_pct(v, 50), 1), "p95": round(_pct(v, 95), 1), "mean": round(statistics.fmean(v), 1)}

    out = {
        "dataset": f"BEIR/{args.dataset}", "strategy": strategy.value, "queries": len(rows),
        "concurrency": 1, "finished_at": time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime()),
        "end_to_end_retrieval_ms": stat("wall_ms"),
        "query_embedding_ms": stat("embed_ms"),
        "vector_search_ms": stat("vector_ms"), "bm25_search_ms": stat("bm25_ms"),
        "retrieval_excluding_embedding_ms": {
            "p50": round(_pct([r["wall_ms"] - r["embed_ms"] for r in rows], 50), 1),
            "p95": round(_pct([r["wall_ms"] - r["embed_ms"] for r in rows], 95), 1),
        },
    }
    path = BEIR_DIR / "results" / f"{args.dataset}-latency-{strategy.value}.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
