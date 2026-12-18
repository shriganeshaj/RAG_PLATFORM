"""Does the candidate pre-filter ever drop a gold chunk? (offline: retrieval only, no LLM)

Builds the same candidate pools as run_rerank_benchmark.py, applies `filter_candidates` exactly as the chat path does,
and compares gold-labelled retrieval metrics (hit@K, fact coverage@K, MRR, nDCG@K, recall of gold chunks in the pool)
with and without it. Reports every gold chunk the filter removed, with the reason.

    python scripts/check_prefilter_recall.py --data-dir data/ai_bench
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--collection", default=L.DEFAULT_COLLECTION)
    ap.add_argument("--out", default=str(BACKEND / "benchmarks" / "latency_opt" / "prefilter_recall.json"))
    a = ap.parse_args()
    ctx = L.open_context(a.data_dir, a.collection, embed_cache=BACKEND / "benchmarks" / "ai_collection" / "work" / "embed_cache.sqlite")
    from app.models.schemas import RetrievalStrategy
    from app.services.evaluation.quality_eval import RankedChunk, relevant_chunk_ids, score_retrieval
    from app.services.retrieval.candidate_filter import filter_candidates
    from app.services.retrieval.planned_retrieval import run_planned_retrieval
    from app.services.retrieval.query_classifier import get_query_classifier

    by_id = {c.chunk_id: c for c in ctx.corpus}
    items = [it for it in ctx.items if it.get("answerable", True)]
    budget = ctx.settings.rerank_input_k
    keep = ctx.settings.candidate_prefilter_keep_at_least
    rows, lost = [], []
    for it in items:
        plan = get_query_classifier().classify(it["question"]).to_plan()
        planned = run_planned_retrieval(
            ctx.service, retrieval_plan=plan, multi_hop_planner=None, query=it["question"], collection_id=ctx.collection,
            top_k=max(ctx.settings.top_k, budget), document_id=None, strategy=RetrievalStrategy.HYBRID_RRF,
            modalities=None, expand_graph=None, expand_entities=None, access=None)
        pool = planned.result.chunks[:budget]
        kept, report = filter_candidates(pool, it["question"], keep_at_least=keep)
        gold = relevant_chunk_ids(it["facts"], ctx.corpus)
        dropped_gold = [r for r in report.removed if r["chunk_id"] in gold]
        for r in dropped_gold:
            lost.append({"id": it["id"], **r})

        def metrics(chunks):
            ranked = [RankedChunk(c.chunk_id, by_id[c.chunk_id].document, by_id[c.chunk_id].text) for c in chunks if c.chunk_id in by_id]
            m5, m10 = score_retrieval(it["facts"], ranked, ctx.corpus, 5), score_retrieval(it["facts"], ranked, ctx.corpus, 10)
            return {"hit@5": m5.get("hit_rate", 0.0), "mrr": m10.get("mrr", 0.0), "ndcg@5": m5.get("ndcg", 0.0),
                    "fact_cov@5": m5["fact_coverage"], "gold_in_pool": sum(1 for c in chunks if c.chunk_id in gold) / max(1, len(gold))}
        rows.append({"id": it["id"], "pool": len(pool), "kept": len(kept), "removed": report.telemetry()["by_reason"],
                     "without": metrics(pool), "with": metrics(kept)})
    keys = ("hit@5", "mrr", "ndcg@5", "fact_cov@5", "gold_in_pool")
    summary = {k: {"without": round(statistics.mean(r["without"][k] for r in rows), 4), "with": round(statistics.mean(r["with"][k] for r in rows), 4)} for k in keys}
    out = {"questions": len(rows), "budget": budget, "keep_at_least": keep,
           "candidates_removed_total": sum(r["pool"] - r["kept"] for r in rows), "candidates_total": sum(r["pool"] for r in rows),
           "questions_with_any_removal": sum(1 for r in rows if r["pool"] != r["kept"]),
           "gold_chunks_removed": lost, "summary": summary, "rows": rows}
    Path(a.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k != "rows"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
