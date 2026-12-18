"""Controlled fusion / candidate-depth ablation on the collection benchmark.

Every configuration is scored on the SAME candidate lists: for each answerable question the
dense list, the keyword list and the exact-identifier list are collected ONCE (100 deep, from
the isolated copy, with the real query embedding), and each fusion variant is then computed
offline from those lists. So the only thing that differs between rows is the fusion rule or the
depth -- not the query, the filters, the candidate budget, or the embedding call.

Rows are compared with the PRODUCTION configuration (RRF k=60, 20 per source, exact weight 2) by
paired bootstrap on the per-question score and an exact sign test. A difference is reported
"credible" only when the 95% CI excludes zero AND the sign test agrees: with 63 questions a
two-point gap is noise, and this report says so instead of declaring a winner.

    python scripts/run_retrieval_ablation.py --data-dir data/ai_bench --label fusion
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND / "scripts"))

import retrieval_diag_lib as L  # noqa: E402

DEEP = 100
KS = (1, 3, 5, 10, 20)
SUBSETS = {
    "cross_doc+multi_hop": {"cross_doc", "multi_hop", "comparison"},
    "technical_identifier (exact_number)": {"exact_number"},
    "table": {"table"},
    "factual+definition+procedural": {"factual", "definition", "procedural"},
}


# ---------------------------------------------------------------------------
# Candidate collection (once per question)
# ---------------------------------------------------------------------------

def collect(ctx, items: list[dict]) -> dict[str, dict]:
    from app.services.retrieval.query_terms import build_phrase_query, extract_phrases

    svc, cid = ctx.service, ctx.collection
    out: dict[str, dict] = {}
    for n, item in enumerate(items, start=1):
        q = item["question"]
        timings: dict = {}
        dense = svc._dense(q, cid, DEEP, None, None, None, None, timings)
        sparse = svc._sparse(q, cid, DEEP, None, None, None, None, timings)
        exact = []
        phrase = build_phrase_query(extract_phrases(q))
        if phrase:
            exact = svc._sparse(q, cid, 20, None, None, None, None, timings, phrase, "exact_search")
        out[item["id"]] = {
            "dense": [(c.chunk_id, float(c.score)) for c in dense],
            "sparse": [(c.chunk_id, float(c.score)) for c in sparse],
            "exact": [(c.chunk_id, float(c.score)) for c in exact],
        }
        if n % 10 == 0:
            print(f"  collected {n}/{len(items)}", flush=True)
    return out


# ---------------------------------------------------------------------------
# Fusion rules (mirror RetrievalService._rrf_fuse / _weighted_fuse)
# ---------------------------------------------------------------------------

def rrf(lists: list[tuple[list[tuple[str, float]], float]], k: int) -> list[str]:
    fused: dict[str, float] = defaultdict(float)
    for lst, w in lists:
        for rank, (cid, _s) in enumerate(lst):
            fused[cid] += w / (k + rank + 1)
    return [cid for cid, _ in sorted(fused.items(), key=lambda x: -x[1])]


def _norm(lst: list[tuple[str, float]], lower_is_better: bool) -> dict[str, float]:
    if not lst:
        return {}
    raw = [s for _, s in lst]
    lo, hi = min(raw), max(raw)
    span = hi - lo
    out = {}
    for cid, s in lst:
        v = 1.0 if span == 0 else (s - lo) / span
        out[cid] = 1.0 - v if (lower_is_better and span != 0) else v
    return out


def weighted(dense, sparse, wd: float, ws: float) -> list[str]:
    fused: dict[str, float] = defaultdict(float)
    for cid, v in _norm(dense, True).items():
        fused[cid] += wd * v
    for cid, v in _norm(sparse, False).items():
        fused[cid] += ws * v
    return [cid for cid, _ in sorted(fused.items(), key=lambda x: -x[1])]


def build_configs() -> dict[str, Any]:
    cfgs: dict[str, Any] = {}
    cfgs["dense_only (d=20)"] = lambda c: [i for i, _ in c["dense"][:20]]
    cfgs["keyword_only (d=20)"] = lambda c: [i for i, _ in c["sparse"][:20]]
    cfgs["PRODUCTION rrf k=60 d=20 exact*2"] = lambda c: rrf([(c["dense"][:20], 1), (c["sparse"][:20], 1), (c["exact"], 2)], 60)
    cfgs["rrf k=60 d=20 no-exact"] = lambda c: rrf([(c["dense"][:20], 1), (c["sparse"][:20], 1)], 60)
    for k in (5, 10, 20, 30, 100):
        cfgs[f"rrf k={k} d=20"] = (lambda kk: lambda c: rrf([(c["dense"][:20], 1), (c["sparse"][:20], 1), (c["exact"], 2)], kk))(k)
    for d in (10, 30, 50, 100):
        cfgs[f"rrf k=60 d={d}"] = (lambda dd: lambda c: rrf([(c["dense"][:dd], 1), (c["sparse"][:dd], 1), (c["exact"], 2)], 60))(d)
    for wd, ws in ((0.5, 1.0), (2.0, 1.0), (1.0, 1.5), (1.0, 2.0)):
        cfgs[f"rrf k=60 d=20 w_dense={wd} w_sparse={ws}"] = (
            lambda a, b: lambda c: rrf([(c["dense"][:20], a), (c["sparse"][:20], b), (c["exact"], 2)], 60))(wd, ws)
    cfgs["weighted 0.5/0.5 d=20 (production weights)"] = lambda c: weighted(c["dense"][:20], c["sparse"][:20], 0.5, 0.5)
    for wd in (0.2, 0.3, 0.4):
        cfgs[f"weighted {wd}/{round(1 - wd, 1)} d=20"] = (lambda w: lambda c: weighted(c["dense"][:20], c["sparse"][:20], w, 1 - w))(wd)
    cfgs["weighted 0.3/0.7 d=50"] = lambda c: weighted(c["dense"][:50], c["sparse"][:50], 0.3, 0.7)
    return cfgs


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def score_all(ctx, items: list[dict], cands: dict[str, dict], cfgs: dict[str, Any]) -> dict[str, dict]:
    from app.services.evaluation.quality_eval import RankedChunk, compute_all_metrics, relevant_chunk_ids, _facts_covered

    gold = {it["id"]: relevant_chunk_ids(it["facts"], ctx.corpus) for it in items}
    results: dict[str, dict] = {}
    for name, fn in cfgs.items():
        per_q: dict[str, dict[str, float]] = {}
        t0 = time.perf_counter()
        for it in items:
            ids = fn(cands[it["id"]])
            rel = gold[it["id"]]
            row: dict[str, float] = {}
            for k in KS:
                row[f"hit@{k}"] = float(any(i in rel for i in ids[:k]))
            m10 = compute_all_metrics(ids, rel, 10)
            row["mrr@10"], row["ndcg@10"] = m10["mrr"], m10["ndcg"]
            row["recall@10"], row["precision@5"] = m10["recall"], compute_all_metrics(ids, rel, 5)["precision"]
            ranked5 = [c for c in (ctx.view.chunk(i) for i in ids[:5]) if c is not None]
            row["fact_cov@5"] = len(_facts_covered(it["facts"], ranked5)) / len(it["facts"])
            ranked10 = [c for c in (ctx.view.chunk(i) for i in ids[:10]) if c is not None]
            row["fact_cov@10"] = len(_facts_covered(it["facts"], ranked10)) / len(it["facts"])
            per_q[it["id"]] = row
        results[name] = {"per_q": per_q, "compute_ms": round((time.perf_counter() - t0) * 1000 / max(1, len(items)), 3)}
    return results


def summarize(items: list[dict], results: dict[str, dict], ref: str) -> dict:
    cats = {it["id"]: it["category"] for it in items}
    metrics = ["hit@5", "hit@10", "hit@20", "mrr@10", "ndcg@10", "fact_cov@5"]
    table = []
    ref_q = results[ref]["per_q"]
    ids = [it["id"] for it in items]
    for name, r in results.items():
        mean = lambda sel, m: round(sum(r["per_q"][i][m] for i in sel) / len(sel), 4) if sel else None  # noqa: E731
        row: dict[str, Any] = {"config": name, **{m: mean(ids, m) for m in metrics}}
        row["delta_vs_prod"] = {}
        for m in ("hit@5", "mrr@10", "ndcg@10", "fact_cov@5"):
            row["delta_vs_prod"][m] = L.paired_delta([ref_q[i][m] for i in ids], [r["per_q"][i][m] for i in ids])
        row["subsets"] = {}
        for sname, cset in SUBSETS.items():
            sel = [i for i in ids if cats[i] in cset]
            row["subsets"][sname] = {"n": len(sel), "hit@5": mean(sel, "hit@5"), "hit@10": mean(sel, "hit@10"),
                                     "mrr@10": mean(sel, "mrr@10"), "fact_cov@5": mean(sel, "fact_cov@5")}
        table.append(row)
    return {"reference": ref, "n_questions": len(ids), "rows": table}


def contribution(items: list[dict], cands: dict[str, dict], ctx) -> dict:
    """Does dense add relevant candidates the keyword index does not find (and vice versa)?"""
    from app.services.evaluation.quality_eval import relevant_chunk_ids

    out = {}
    for depth in (5, 10, 20, 100):
        d_only = s_only = both = neither = 0
        for it in items:
            rel = relevant_chunk_ids(it["facts"], ctx.corpus)
            c = cands[it["id"]]
            d = any(i in rel for i, _ in c["dense"][:depth])
            s = any(i in rel for i, _ in c["sparse"][:depth])
            d_only += d and not s
            s_only += s and not d
            both += d and s
            neither += (not d) and (not s)
        out[f"top{depth}"] = {"dense_only": d_only, "keyword_only": s_only, "both": both, "neither": neither}
    return out


def render(summary: dict, contrib: dict) -> str:
    L_ = ["# Fusion and candidate-depth ablation", "",
          f"Identical candidate lists for every row; {summary['n_questions']} answerable questions; "
          f"reference = `{summary['reference']}`.",
          "Delta columns are paired (same questions) with a bootstrap 95% CI; **bold** = credible "
          "(CI excludes 0 and the exact sign test p<0.05). With n=63 most gaps are NOT credible.", "",
          "| config | hit@5 | hit@10 | hit@20 | MRR@10 | nDCG@10 | fact cov@5 | Δhit@5 [95% CI] | ΔMRR@10 [95% CI] |",
          "|---|---|---|---|---|---|---|---|---|"]
    for r in summary["rows"]:
        def cell(m):
            d = r["delta_vs_prod"][m]
            txt = f"{d['mean_delta']:+.3f} [{d['ci95'][0]:+.3f}, {d['ci95'][1]:+.3f}]"
            return f"**{txt}**" if d["credible"] else txt
        L_.append(f"| {r['config']} | {r['hit@5']} | {r['hit@10']} | {r['hit@20']} | {r['mrr@10']} | {r['ndcg@10']} | "
                  f"{r['fact_cov@5']} | {cell('hit@5')} | {cell('mrr@10')} |")
    L_ += ["", "## Where each source finds the gold passage (answerable questions)", "",
           "| depth | dense only | keyword only | both | neither |", "|---|---|---|---|---|"]
    for k, v in contrib.items():
        L_.append(f"| {k} | {v['dense_only']} | {v['keyword_only']} | {v['both']} | {v['neither']} |")
    L_ += ["", "## Subsets (hit@5 / MRR@10 / fact coverage@5)", ""]
    names = list(SUBSETS)
    L_ += ["| config | " + " | ".join(f"{n} (n={summary['rows'][0]['subsets'][n]['n']})" for n in names) + " |",
           "|---|" + "---|" * len(names)]
    for r in summary["rows"]:
        L_.append(f"| {r['config']} | " + " | ".join(
            f"{r['subsets'][n]['hit@5']} / {r['subsets'][n]['mrr@10']} / {r['subsets'][n]['fact_cov@5']}" for n in names) + " |")
    return "\n".join(L_) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--collection", default=L.DEFAULT_COLLECTION)
    ap.add_argument("--items", nargs="+", type=Path, default=[L.DEFAULT_ITEMS])
    ap.add_argument("--label", default="fusion")
    ap.add_argument("--out-dir", type=Path, default=BACKEND / "benchmarks" / "ai_collection" / "results" / "ablations")
    ap.add_argument("--embed-cache", type=Path, default=BACKEND / "benchmarks" / "ai_collection" / "work" / "embed_cache.sqlite")
    args = ap.parse_args()

    ctx = L.open_context(args.data_dir, args.collection, args.items, embed_cache=args.embed_cache)
    items = [i for i in ctx.items if i.get("answerable", True)]
    print(f"{len(items)} answerable questions, {len(ctx.corpus)} chunks", flush=True)
    cands = collect(ctx, items)
    cfgs = build_configs()
    results = score_all(ctx, items, cands, cfgs)
    ref = "PRODUCTION rrf k=60 d=20 exact*2"
    summary = summarize(items, results, ref)
    contrib = contribution(items, cands, ctx)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / f"{args.label}.json").write_text(json.dumps({"summary": summary, "contribution": contrib}, indent=1), encoding="utf-8")
    md = render(summary, contrib)
    (args.out_dir / f"{args.label}.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
