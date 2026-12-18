"""Reranker ablation on the production candidate pool of every answerable benchmark question.

For each question the candidate pool is built exactly as the chat path builds it (planned
retrieval, top `rerank_input_k`), then each reranker VARIANT re-scores the SAME pool:

    retrieval   no reranking (the pool order; the floor every reranker has to beat)
    llm_single  the legacy listwise call: every candidate in one prompt (the window overflow
                that made 51/76 baseline reranks fall back to retrieval order)
    llm_batched the window-aware listwise reranker (candidates packed into as few calls as fit)
    xenc        the local cross-encoder (BAAI/bge-reranker-v2-m3 by default)

Per variant: hit@5/10, MRR@10, nDCG@5/10, gold-fact coverage@5, rerank latency, calls, fallbacks
(a fallback means that question was NOT actually reranked, so it is reported separately from
the quality numbers), and paired deltas vs retrieval order.

    python scripts/run_rerank_benchmark.py --data-dir data/ai_bench_ctl --variants retrieval,llm_batched,xenc

Operates on a COPY of the data directory only.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND / "scripts"))

import retrieval_diag_lib as L  # noqa: E402

RESULTS = BACKEND / "benchmarks" / "ai_collection" / "results" / "rerank"
DEFAULT_CACHE = BACKEND / "benchmarks" / "ai_collection" / "work" / "embed_cache.sqlite"


def _percentile(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    return s[min(len(s) - 1, int(round(p * (len(s) - 1))))]


def build_reranker(variant: str, settings):
    from app.services.reranking.reranker_service import LLMReranker

    s = settings.model_copy(update={"cache_enabled": False, "rerank_timeout_ms": 180000})
    if variant == "llm_batched":
        return LLMReranker(settings=s)
    if variant == "llm_single":
        # Legacy behaviour: one prompt with everything, no window packing.
        r = LLMReranker(settings=s)
        r._plan_batches = lambda q, chunks: ([list(range(len(chunks)))],  # type: ignore[assignment]
                                              {i: __import__("app.services.reranking.reranker_service",
                                                             fromlist=["x"])._describe_candidate(c)
                                               for i, c in enumerate(chunks)})
        return r
    if variant == "xenc":
        from app.services.reranking.cross_encoder import get_cross_encoder
        return LLMReranker(score_fn=get_cross_encoder(s), settings=s)
    if variant.startswith(("xenc:", "onnx:")):
        # xenc:<hf-model>[@maxlen]            torch cross-encoder
        # onnx:<hf-model>[@maxlen][:fp32]     ONNX Runtime, int8-quantised unless ":fp32"
        kind, _, rest = variant.partition(":")
        quant = True
        if rest.endswith(":fp32"):
            rest, quant = rest[: -len(":fp32")], False
        model, _, maxlen = rest.partition("@")
        update = {"rerank_backend": "cross_encoder" if kind == "xenc" else "onnx",
                  "rerank_cross_encoder_model": model, "rerank_onnx_quantize": quant,
                  "rerank_local_timeout_ms": 600000, "rerank_min_score": 0.0}
        if maxlen:
            update["rerank_cross_encoder_max_length"] = int(maxlen)
        from app.services.reranking.cross_encoder import get_cross_encoder
        s2 = s.model_copy(update=update)
        return LLMReranker(score_fn=get_cross_encoder(s2), settings=s2)
    raise SystemExit(f"unknown variant {variant}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--collection", default=L.DEFAULT_COLLECTION)
    ap.add_argument("--variants", default="retrieval,llm_batched,xenc")
    ap.add_argument("--label", default=None)
    ap.add_argument("--limit", type=int, default=0, help="first N answerable questions (smoke)")
    ap.add_argument("--candidates", type=int, default=0, help="override candidate budget (default rerank_input_k)")
    ap.add_argument("--embed-cache", type=Path, default=DEFAULT_CACHE)
    args = ap.parse_args()
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")

    ctx = L.open_context(args.data_dir, args.collection, embed_cache=args.embed_cache)
    from app.models.schemas import RetrievalStrategy
    from app.services.evaluation.quality_eval import RankedChunk, score_retrieval
    from app.services.retrieval.planned_retrieval import run_planned_retrieval
    from app.services.retrieval.query_classifier import get_query_classifier

    variants = [v.strip() for v in args.variants.split(",") if v.strip()]
    label = args.label or f"{args.data_dir.name}"
    items = [it for it in ctx.items if it.get("answerable", True)]
    if args.limit:
        items = items[: args.limit]
    budget = args.candidates or ctx.settings.rerank_input_k
    by_id = {c.chunk_id: c for c in ctx.corpus}
    from app.services.evaluation.quality_eval import relevant_chunk_ids
    gold_ids = {it['id']: relevant_chunk_ids(it['facts'], ctx.corpus) for it in items}

    # Pools first: retrieval is deterministic with the embedding cache, so build once.
    pools = {}
    for it in items:
        plan = get_query_classifier().classify(it["question"]).to_plan()
        planned = run_planned_retrieval(
            ctx.service, retrieval_plan=plan, multi_hop_planner=None, query=it["question"],
            collection_id=ctx.collection, top_k=max(ctx.settings.top_k, budget), document_id=None,
            strategy=RetrievalStrategy.HYBRID_RRF, modalities=None, expand_graph=None,
            expand_entities=None, access=None,
        )
        pools[it["id"]] = planned.result.chunks[:budget] if budget else planned.result.chunks
    print(f"{len(items)} pools built (budget {budget}); variants: {variants}", flush=True)

    import psutil

    proc = psutil.Process()
    rows: dict[str, dict[str, dict]] = {v: {} for v in variants}
    resources: dict[str, dict] = {}
    for variant in variants:
        rss_before = proc.memory_info().rss / 1e6
        t_build = time.perf_counter()
        reranker = None if variant == "retrieval" else build_reranker(variant, ctx.settings)
        init_s = None
        if variant == "xenc" or variant.startswith(("xenc:", "onnx:")):
            t0 = time.perf_counter()
            reranker._score_fn.warm_up() if hasattr(reranker._score_fn, "warm_up") else None
            init_s = time.perf_counter() - t_build            # cold initialisation: build + model load + warm-up
            print(f"  xenc cold init {init_s:.1f}s (warm_up alone {time.perf_counter() - t0:.1f}s)", flush=True)
        rss_loaded = proc.memory_info().rss / 1e6
        cpu0, wall0 = sum(proc.cpu_times()[:2]), time.perf_counter()
        for n, it in enumerate(items, 1):
            chunks = [c.model_copy(deep=True) for c in pools[it["id"]]]
            t0 = time.perf_counter()
            if reranker is None:
                ordered, fallbacks, calls = chunks, [], 0
            else:
                ordered = reranker.rerank(it["question"], chunks, top_k=None)
                fallbacks = list(reranker.last_stats.fallbacks)
                calls = reranker.last_stats.batches
            ms = (time.perf_counter() - t0) * 1000
            ranked = [RankedChunk(c.chunk_id, by_id[c.chunk_id].document, by_id[c.chunk_id].text)
                      for c in ordered if c.chunk_id in by_id]
            m5 = score_retrieval(it["facts"], ranked, ctx.corpus, 5)
            m10 = score_retrieval(it["facts"], ranked, ctx.corpus, 10)
            rank = next((i for i, c in enumerate(ranked, 1) if c.chunk_id in gold_ids[it["id"]]), None)
            rows[variant][it["id"]] = {
                "category": it["category"], "ms": round(ms, 1), "calls": calls, "fallbacks": fallbacks,
                "kept": len(ordered), "best_gold_rank": rank,
                "retrieval_order": [c.chunk_id for c in pools[it["id"]]],
                "raw_scores": ({c.chunk_id: round(float(c.score), 4) for c in chunks} if reranker is not None and not fallbacks else None),
                "hit@5": m5.get("hit_rate", 0.0), "hit@10": m10.get("hit_rate", 0.0),
                "mrr": m10.get("mrr", 0.0), "ndcg@5": m5.get("ndcg", 0.0), "ndcg@10": m10.get("ndcg", 0.0),
                "fact_cov@5": m5["fact_coverage"], "fact_cov@10": m10["fact_coverage"],
            }
            print(f"  {variant:12s} {n:2d}/{len(items)} {it['id']:8s} rank={rank} {ms:7.0f}ms calls={calls} fb={fallbacks}", flush=True)
        wall = time.perf_counter() - wall0
        cpu = sum(proc.cpu_times()[:2]) - cpu0
        # Note the process also runs the harness itself; for "retrieval" (no model) this is the floor.
        resources[variant] = {
            "cold_init_s": None if init_s is None else round(init_s, 2),
            "first_call_ms": rows[variant][items[0]["id"]]["ms"],
            "rss_mb_before": round(rss_before), "rss_mb_loaded": round(rss_loaded), "rss_mb_after": round(proc.memory_info().rss / 1e6),
            "cpu_seconds": round(cpu, 1), "wall_seconds": round(wall, 1), "cpu_cores_avg": round(cpu / wall, 2) if wall else None,
            "logical_cpus": psutil.cpu_count(), "system_cpu_pct_during": None,
        }

    RESULTS.mkdir(parents=True, exist_ok=True)
    import platform

    pool_sizes = [len(pools[it["id"]]) for it in items]
    out = {"label": label, "budget": budget, "n": len(items), "rows": rows, "resources": resources,
           "pool_size": {"min": min(pool_sizes), "mean": round(statistics.mean(pool_sizes), 1), "max": max(pool_sizes)},
           "host": {"cpu": platform.processor(), "logical_cpus": psutil.cpu_count(),
                    "system_cpu_pct_at_end": psutil.cpu_percent(interval=1.0),
                    "free_mem_gb": round(psutil.virtual_memory().available / 1e9, 1)}}
    (RESULTS / f"{label}.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(render(label, rows, items, out))
    (RESULTS / f"{label}.md").write_text(render(label, rows, items, out), encoding="utf-8")
    return 0


def render(label: str, rows: dict, items: list[dict], meta: dict | None = None) -> str:
    keys = ("hit@5", "hit@10", "mrr", "ndcg@5", "fact_cov@5")
    ids = [it["id"] for it in items]
    base = rows.get("retrieval")
    md = [f"# Reranker ablation: {label}", "", f"{len(ids)} answerable questions, same candidate pool for every variant.", "",
          "| variant | reranked ok | " + " | ".join(keys) + " | latency P50 / P95 / P99 (ms) | calls |", "|---|---|" + "---|" * (len(keys) + 2)]
    for v, r in rows.items():
        ok = [i for i in ids if not r[i]["fallbacks"]]
        ms = [r[i]["ms"] for i in ids]
        calls = statistics.mean(r[i]["calls"] for i in ids)
        md.append(f"| {v} | {len(ok)}/{len(ids)} | " + " | ".join(f"{statistics.mean(r[i][k] for i in ids):.3f}" for k in keys)
                  + f" | {_percentile(ms, .5):.0f} / {_percentile(ms, .95):.0f} / {_percentile(ms, .99):.0f} | {calls:.1f} |")
    if meta and meta.get("resources"):
        h = meta.get("host", {})
        md += ["", f"Candidates per question: {meta['pool_size']}. Host: {h.get('cpu')}, {h.get('logical_cpus')} logical CPUs, "
               f"system CPU {h.get('system_cpu_pct_at_end')}% / {h.get('free_mem_gb')} GB free at the end of the run.", "",
               "| variant | cold init s | first call ms | RSS MB before -> loaded -> after | process CPU s / wall s (avg cores) |", "|---|---|---|---|---|"]
        for v, x in meta["resources"].items():
            md.append(f"| {v} | {x['cold_init_s'] if x['cold_init_s'] is not None else '-'} | {x['first_call_ms']:.0f} | "
                      f"{x['rss_mb_before']} -> {x['rss_mb_loaded']} -> {x['rss_mb_after']} | {x['cpu_seconds']} / {x['wall_seconds']} ({x['cpu_cores_avg']}) |")
    if base:
        md += ["", "## Paired delta vs retrieval order (all questions, then only those the reranker actually scored)", "",
               "| variant | metric | delta [95% CI] | W/L/T | sign p | | delta, scored-only |", "|---|---|---|---|---|---|---|"]
        for v, r in rows.items():
            if v == "retrieval":
                continue
            scored = [i for i in ids if not r[i]["fallbacks"]]
            for k in ("hit@5", "mrr", "ndcg@5", "fact_cov@5"):
                d = L.paired_delta([base[i][k] for i in ids], [r[i][k] for i in ids])
                ds = L.paired_delta([base[i][k] for i in scored], [r[i][k] for i in scored]) if scored else None
                t = f"{d['mean_delta']:+.3f} [{d['ci95'][0]:+.3f}, {d['ci95'][1]:+.3f}]"
                md.append(f"| {v} | {k} | {'**' + t + '**' if d['credible'] else t} | {d['wins']}/{d['losses']}/{d['ties']} | {d['sign_test_p']} | "
                          f"| {'%+.3f (n=%d)' % (ds['mean_delta'], len(scored)) if ds else '-'} |")
        md += ["", "## By category: hit@5 / MRR", "", "| category | n | " + " | ".join(rows) + " |", "|---|---|" + "---|" * len(rows)]
        cats = sorted({it["category"] for it in items})
        for c in cats:
            sel = [i for i in ids if base[i]["category"] == c]
            md.append(f"| {c} | {len(sel)} | " + " | ".join(
                f"{statistics.mean(r[i]['hit@5'] for i in sel):.2f} / {statistics.mean(r[i]['mrr'] for i in sel):.2f}"
                for r in rows.values()) + " |")
    md += ["", "## Fallbacks (question NOT reranked)", ""]
    for v, r in rows.items():
        fb = {i: r[i]["fallbacks"] for i in ids if r[i]["fallbacks"]}
        md.append(f"- {v}: {len(fb)} " + (str(fb) if fb else ""))
    return "\n".join(md) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())
