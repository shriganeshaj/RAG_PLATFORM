"""Offline comparison of rerank POLICIES on stored LLM scores (no new LLM calls).

`run_rerank_benchmark.py` stores, per question, the retrieval order of the candidate pool and the
raw reranker score of every candidate. How those scores are TURNED INTO the final order is a
policy that can be varied without asking the model again:

    retrieval         the pool order (floor)
    llm               order by LLM score only (ties keep retrieval order), nothing dropped
    llm+filter        production: as above, then drop score < min_score (keep at least 1)
    llm+filter+keepN  the same filter, but never fewer than N candidates
    blend rrf(k)      reciprocal-rank blend of the retrieval order and the LLM order,
                      1/(k+rank_retrieval) + 1/(k+rank_llm); nothing dropped

The reason for the blend: the LLM scorer sometimes gives a whole batch 0.0, including a passage
that holds the answer (e.g. ab-03, cs-06). The retrieval rank is independent evidence; ignoring it
turns one bad judgement into a lost passage. Every row is compared with the production policy by
paired bootstrap, and the blend constant is reported as a sweep (not a single cherry-picked
value) so the sensitivity is visible.

    python scripts/simulate_rerank_policy.py results/rerank/rerank_ctl_batched2.json --data-dir data/ai_bench_ctl
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND / "scripts"))

import retrieval_diag_lib as L  # noqa: E402

RESULTS = BACKEND / "benchmarks" / "ai_collection" / "results" / "rerank"
VARIANT = "llm_batched"


def policies(min_score: float):
    def order_llm(ret, sc):
        return sorted(ret, key=lambda c: -sc[c])          # stable: ties keep retrieval order

    def llm(ret, sc):
        return order_llm(ret, sc)

    def filt(n_keep):
        def f(ret, sc):
            ordered = order_llm(ret, sc)
            kept = [c for c in ordered if sc[c] >= min_score]
            if len(kept) < max(1, n_keep):
                kept = ordered[: max(1, n_keep)]
            return kept
        return f

    def blend(k):
        def f(ret, sc):
            rank_llm = {c: i for i, c in enumerate(order_llm(ret, sc), 1)}
            return sorted(ret, key=lambda c: -(1 / (k + ret.index(c) + 1) + 1 / (k + rank_llm[c])))
        return f

    out = {
        "retrieval": lambda ret, sc: list(ret),
        "llm (no filter)": llm,
        f"llm+filter {min_score} (PRODUCTION)": filt(1),
        f"llm+filter {min_score} keep>=3": filt(3),
        f"llm+filter {min_score} keep>=5": filt(5),
        f"llm+filter {min_score} keep>=8": filt(8),
    }
    for k in (2, 5, 10, 20, 60):
        out[f"blend rrf k={k}"] = blend(k)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", type=Path, help="results/rerank/<label>.json from run_rerank_benchmark.py")
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--collection", default=L.DEFAULT_COLLECTION)
    ap.add_argument("--min-score", type=float, default=0.15)
    ap.add_argument("--label", default=None)
    args = ap.parse_args()

    data = json.loads(args.run.read_text(encoding="utf-8"))
    rows = data["rows"][VARIANT]
    ctx = L.open_context(args.data_dir, args.collection)
    from app.services.evaluation.quality_eval import RankedChunk, relevant_chunk_ids, score_retrieval

    items = {it["id"]: it for it in ctx.items if it.get("answerable", True)}
    by_id = {c.chunk_id: c for c in ctx.corpus}
    usable = [q for q, r in rows.items() if r["raw_scores"] and q in items]
    skipped = [q for q in rows if q not in usable]
    pol = policies(args.min_score)
    ref = f"llm+filter {args.min_score} (PRODUCTION)"

    per: dict[str, dict[str, dict]] = {name: {} for name in pol}
    for q in usable:
        it, r = items[q], rows[q]
        ret, sc = r["retrieval_order"], r["raw_scores"]
        gold = relevant_chunk_ids(it["facts"], ctx.corpus)
        for name, fn in pol.items():
            ids = fn(ret, sc)
            ranked = [RankedChunk(i, by_id[i].document, by_id[i].text) for i in ids if i in by_id]
            m5, m10 = score_retrieval(it["facts"], ranked, ctx.corpus, 5), score_retrieval(it["facts"], ranked, ctx.corpus, 10)
            top5 = [i for i in ids[:5]]
            per[name][q] = {
                "hit@5": m5.get("hit_rate", 0.0), "hit@10": m10.get("hit_rate", 0.0), "mrr": m10.get("mrr", 0.0),
                "ndcg@5": m5.get("ndcg", 0.0), "fact_cov@5": m5["fact_coverage"],
                "ctx_precision@5": (sum(1 for i in top5 if i in gold) / len(top5)) if top5 else 0.0,
                "kept": float(len(ids)),
            }

    keys = ("hit@5", "hit@10", "mrr", "ndcg@5", "fact_cov@5", "ctx_precision@5", "kept")
    md = [f"# Rerank policy simulation: {args.run.stem}", "",
          f"{len(usable)} questions with stored LLM scores ({len(skipped)} excluded: reranker fell back {skipped}). "
          f"Reference = production policy (`{ref}`). Paired deltas, **bold** = credible.", "",
          "| policy | " + " | ".join(keys) + " | ΔMRR vs prod [95% CI] | Δhit@10 vs prod | Δnd@5 vs prod |", "|---|" + "---|" * (len(keys) + 3)]
    summary = {}
    for name in pol:
        vals = {k: statistics.mean(per[name][q][k] for q in usable) for k in keys}
        cells = []
        for m in ("mrr", "hit@10", "ndcg@5"):
            d = L.paired_delta([per[ref][q][m] for q in usable], [per[name][q][m] for q in usable])
            summary[f"{name}|{m}"] = d
            t = f"{d['mean_delta']:+.3f} [{d['ci95'][0]:+.3f}, {d['ci95'][1]:+.3f}]" if m == "mrr" else f"{d['mean_delta']:+.3f}"
            cells.append(f"**{t}**" if d["credible"] else t)
        md.append(f"| {name} | " + " | ".join(f"{vals[k]:.3f}" if k != 'kept' else f"{vals[k]:.1f}" for k in keys) + " | " + " | ".join(cells) + " |")
    text = "\n".join(md) + "\n"
    label = args.label or f"policy_{args.run.stem}"
    (RESULTS / f"{label}.md").write_text(text, encoding="utf-8")
    (RESULTS / f"{label}.json").write_text(json.dumps({"per": per, "summary": summary}, indent=1), encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
