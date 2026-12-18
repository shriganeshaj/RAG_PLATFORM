"""Out-of-sample check of the fusion choice.

`run_retrieval_ablation.py` showed score-weighted fusion (dense 0.3 / keyword 0.7) beating the
production RRF on MRR@10 by +0.11 -- but the weights were picked by looking at the same 63
questions they are scored on, which overstates any gain. This script measures what a
practitioner would actually get by TUNING on the benchmark and then deploying on questions they
have not seen:

  repeated stratified k-fold. In each split, the fusion config with the best TRAIN-fold
  objective is chosen from a grid, then scored on the held-out fold only. Each question's
  held-out score is averaged over the repeats, and the "tuned" policy is compared with
  production RRF by paired bootstrap + exact sign test, exactly like the in-sample table.

The grid is the whole family the weighted/RRF options span (dense weight 0.1..0.9, RRF with
source weights), so the selection step has the same freedom the in-sample search had.

    python scripts/run_fusion_cv.py --data-dir data/ai_bench_ctl --label cv_baseline
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND / "scripts"))

import retrieval_diag_lib as L  # noqa: E402
import run_retrieval_ablation as A  # noqa: E402

RESULTS = BACKEND / "benchmarks" / "ai_collection" / "results" / "ablations"
DEFAULT_CACHE = BACKEND / "benchmarks" / "ai_collection" / "work" / "embed_cache.sqlite"


def grid() -> dict:
    cfgs = {"PRODUCTION rrf": lambda c: A.rrf([(c["dense"][:20], 1), (c["sparse"][:20], 1), (c["exact"], 2)], 60)}
    for wd in (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9):
        cfgs[f"weighted {wd:.1f}/{1 - wd:.1f}"] = (lambda w: lambda c: A.weighted(c["dense"][:20], c["sparse"][:20], w, 1 - w))(wd)
    for wd, ws in ((0.5, 1.0), (1.0, 1.5), (1.0, 2.0), (2.0, 1.0)):
        cfgs[f"rrf w_dense={wd} w_sparse={ws}"] = (
            lambda a, b: lambda c: A.rrf([(c["dense"][:20], a), (c["sparse"][:20], b), (c["exact"], 2)], 60))(wd, ws)
    return cfgs


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--collection", default=L.DEFAULT_COLLECTION)
    ap.add_argument("--label", default=None)
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--repeats", type=int, default=20)
    ap.add_argument("--objective", default="mrr@10", choices=["mrr@10", "ndcg@10", "hit@5"])
    ap.add_argument("--embed-cache", type=Path, default=DEFAULT_CACHE)
    args = ap.parse_args()
    label = args.label or f"cv_{args.data_dir.name}"

    ctx = L.open_context(args.data_dir, args.collection, embed_cache=args.embed_cache)
    items = [it for it in ctx.items if it.get("answerable", True)]
    cands = A.collect(ctx, items)
    cfgs = grid()
    res = A.score_all(ctx, items, cands, cfgs)
    ids = [it["id"] for it in items]
    cat = {it["id"]: it["category"] for it in items}
    obj = args.objective
    ref = "PRODUCTION rrf"

    held: dict[str, dict[str, list[float]]] = {m: defaultdict(list) for m in ("mrr@10", "hit@5", "ndcg@10", "fact_cov@5")}
    picks: dict[str, int] = defaultdict(int)
    rng = random.Random(2026)
    for _ in range(args.repeats):
        # stratify by category so every fold sees every question type
        by_cat: dict[str, list[str]] = defaultdict(list)
        for i in ids:
            by_cat[cat[i]].append(i)
        folds: list[list[str]] = [[] for _ in range(args.folds)]
        slot = 0
        for c in sorted(by_cat):
            members = by_cat[c][:]
            rng.shuffle(members)
            for i in members:
                folds[slot % args.folds].append(i)
                slot += 1
        for f in range(args.folds):
            test = set(folds[f])
            train = [i for i in ids if i not in test]
            # the production config wins ties: only a strictly better train score displaces it
            best, best_score = ref, sum(res[ref]["per_q"][i][obj] for i in train) / len(train)
            for name in cfgs:
                s = sum(res[name]["per_q"][i][obj] for i in train) / len(train)
                if s > best_score + 1e-9:
                    best, best_score = name, s
            picks[best] += 1
            for i in test:
                for m in held:
                    held[m][i].append(res[best]["per_q"][i][m])

    md = [f"# Out-of-sample fusion check: {label}", "",
          f"{len(ids)} answerable questions; {args.folds}-fold x {args.repeats} repeats, stratified by category; "
          f"config chosen on the train folds by mean {obj}, scored on the held-out fold only (ties keep production RRF).", ""]
    summary = {}
    md += ["| metric | production RRF | tuned (held-out) | paired delta [95% CI] | W/L/T | sign p |", "|---|---|---|---|---|---|"]
    for m in held:
        base = [res[ref]["per_q"][i][m] for i in ids]
        tuned = [sum(held[m][i]) / len(held[m][i]) for i in ids]
        d = L.paired_delta(base, tuned)
        summary[m] = d
        t = f"{d['mean_delta']:+.3f} [{d['ci95'][0]:+.3f}, {d['ci95'][1]:+.3f}]"
        md.append(f"| {m} | {sum(base) / len(base):.4f} | {sum(tuned) / len(tuned):.4f} | {'**' + t + '**' if d['credible'] else t} | "
                  f"{d['wins']}/{d['losses']}/{d['ties']} | {d['sign_test_p']} |")
    total = sum(picks.values())
    md += ["", "## What the train folds chose", "", "| config | chosen in | share |", "|---|---|---|"]
    for name, n in sorted(picks.items(), key=lambda x: -x[1]):
        md.append(f"| {name} | {n}/{total} | {n / total:.0%} |")
    md += ["", "## In-sample reference (all 63, the optimistic number)", "", "| config | " + obj + " | hit@5 |", "|---|---|---|"]
    for name in cfgs:
        md.append(f"| {name} | {sum(res[name]['per_q'][i][obj] for i in ids) / len(ids):.4f} | "
                  f"{sum(res[name]['per_q'][i]['hit@5'] for i in ids) / len(ids):.4f} |")
    text = "\n".join(md) + "\n"
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / f"{label}.md").write_text(text, encoding="utf-8")
    (RESULTS / f"{label}.json").write_text(json.dumps({"summary": summary, "picks": picks}, indent=1), encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
