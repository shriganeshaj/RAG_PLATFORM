"""Per-question retrieval diagnostics for the collection benchmark.

For every benchmark question this produces ONE structured record answering, stage by stage:

    gold        what evidence is required, where it lives (doc / page / section), and whether
                it is sound (indexed? does the anchored chunk actually contain the answer?)
    candidates  rank + score of each gold chunk in the dense list, the keyword list and the
                exact-identifier list, BEFORE fusion (searched 100 deep, so a miss at the
                production depth of 20 is distinguishable from "never retrievable")
    fusion      rank after RRF, and rank in the production candidate pool (planned retrieval:
                sub-queries, document pins, graph/neighbour expansion, dedup, coverage)
    reranking   (from a recorded end-to-end run) pre/post rerank rank, and WHY the reranker
                did or did not act (HTTP 400 / timeout / ok)
    context     what the generator saw, whether the gold was in it, prompt size
    citations   final cited sources against the gold
    outcome     a root-cause class for every failed question

Nothing here calls an LLM. Query embeddings are cached on disk so a rerun is free and the
numbers are identical run to run.

    python scripts/diagnose_retrieval.py --data-dir data/ai_bench \
        --baseline-run benchmarks/ai_collection/results/ai-default.json \
        --baseline-data-dir data/ai_bench --label baseline

Operates on a COPY of the data directory only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Optional

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND / "scripts"))

import retrieval_diag_lib as L  # noqa: E402  (redirects storage lazily, before any app import)

KS = (5, 10, 20)
DEEP = 100          # how far each source is searched, to tell "beyond depth" from "never"
POOL_DEPTH = 20     # production candidate depth per source (retrieval_candidate_k)
CHARS_PER_TOKEN = 3.6   # conservative for English prose / markdown (used only to FLAG overflow)
GENERATOR_WINDOW = 16384  # google/gemma-4-E4B-it as served (the 400 error message says so)


# ---------------------------------------------------------------------------
# Stage tracing (retrieval only)
# ---------------------------------------------------------------------------

def _gold_ids(item: dict, ctx) -> tuple[set[str], list[set[str]]]:
    from app.services.evaluation.quality_eval import chunk_matches_fact
    per_fact: list[set[str]] = []
    for f in item.get("facts", []):
        per_fact.append({c.chunk_id for c in ctx.corpus if chunk_matches_fact(f, c.text, c.document)})
    return set().union(*per_fact) if per_fact else set(), per_fact


def _rank_map(chunks) -> dict[str, tuple[int, float]]:
    return {c.chunk_id: (i, float(c.score)) for i, c in enumerate(chunks, start=1)}


def trace_stages(ctx, item: dict) -> dict:
    """Run every retrieval stage for one question and record where the gold evidence sits."""
    from app.models.schemas import RetrievalStrategy
    from app.services.retrieval.planned_retrieval import run_planned_retrieval
    from app.services.retrieval.query_classifier import get_query_classifier
    from app.services.retrieval.query_terms import build_phrase_query, extract_phrases

    svc, q, cid = ctx.service, item["question"], ctx.collection
    gold, per_fact = _gold_ids(item, ctx)
    timings: dict[str, float] = {}

    t0 = time.perf_counter()
    dense_all = svc._dense(q, cid, DEEP, None, None, None, None, timings)
    t_dense = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    sparse_all = svc._sparse(q, cid, DEEP, None, None, None, None, timings)
    t_sparse = (time.perf_counter() - t0) * 1000
    exact_all: list = []
    phrase = build_phrase_query(extract_phrases(q))
    if phrase and getattr(ctx.settings, "exact_match_enabled", False):
        exact_all = svc._sparse(q, cid, POOL_DEPTH, None, None, None, None, timings, phrase, "exact_search")

    # snapshot the raw (pre-fusion) scores: _rrf_fuse overwrites chunk.score in place
    dense_rank, sparse_rank, exact_rank = _rank_map(dense_all), _rank_map(sparse_all), _rank_map(exact_all)

    t0 = time.perf_counter()
    fused = svc._rrf_fuse([c.model_copy() for c in dense_all[:POOL_DEPTH]],
                          [c.model_copy() for c in sparse_all[:POOL_DEPTH]],
                          [c.model_copy() for c in exact_all])
    t_fuse = (time.perf_counter() - t0) * 1000
    fused_rank = _rank_map(fused)

    # the production candidate pool, exactly as the chat path builds it
    classification = get_query_classifier().classify(q)
    plan = classification.to_plan()
    t0 = time.perf_counter()
    planned = run_planned_retrieval(
        svc, retrieval_plan=plan, multi_hop_planner=None, query=q, collection_id=cid,
        top_k=max(ctx.settings.top_k, ctx.settings.rerank_input_k), document_id=None,
        strategy=RetrievalStrategy.HYBRID_RRF, modalities=None, expand_graph=None,
        expand_entities=None, access=None,
    )
    t_pool = (time.perf_counter() - t0) * 1000
    pool = planned.result.chunks
    pool_rank = _rank_map(pool)

    def best(rank_map: dict, ids: set[str]) -> Optional[int]:
        hits = [rank_map[i][0] for i in ids if i in rank_map]
        return min(hits) if hits else None

    facts_out = []
    for f, ids in zip(item.get("facts", []), per_fact):
        d, s, e = best(dense_rank, ids), best(sparse_rank, ids), best(exact_rank, ids)
        fz, pl = best(fused_rank, ids), best(pool_rank, ids)
        pre_fusion = [r for r in (d, s, e) if r is not None and r <= POOL_DEPTH]
        if not ids:
            loss = "gold_unindexed"
        elif pl is not None:
            loss = "in_pool_top5" if pl <= 5 else ("in_pool_6_10" if pl <= 10 else "in_pool_11_plus")
        elif pre_fusion:
            loss = "lost_after_candidate_stage"       # was a candidate in some source, absent from the pool
        elif any(r is not None for r in (d, s, e)):
            loss = "beyond_candidate_depth"           # retrievable, but deeper than the pool takes
        else:
            loss = "never_retrieved_top100"
        facts_out.append({
            "fact": f.get("id"), "gold_chunks": sorted(ids),
            "dense_rank": d, "sparse_rank": s, "exact_rank": e, "rrf_rank": fz, "pool_rank": pl,
            "dense_score": next((dense_rank[i][1] for i in ids if i in dense_rank and dense_rank[i][0] == d), None),
            "sparse_score": next((sparse_rank[i][1] for i in ids if i in sparse_rank and sparse_rank[i][0] == s), None),
            "loss_stage": loss,
        })

    def hit_at(rank: Optional[int], k: int) -> bool:
        return rank is not None and rank <= k

    stage_hits = {}
    for name, rmap in (("dense", dense_rank), ("sparse", sparse_rank), ("rrf", fused_rank), ("pool", pool_rank)):
        r = best(rmap, gold)
        stage_hits[name] = {"best_rank": r, **{f"hit@{k}": hit_at(r, k) for k in KS}}

    return {
        "query_class": classification.query_class.value,
        "plan_strategy": plan.retrieval_strategy.value,
        "subqueries": [s.label for s in planned.subqueries],
        "planned_calls": planned.result.stats.get("planned_calls", 1),
        "coverage": (planned.telemetry_extra or {}).get("coverage"),
        "n_gold_chunks": len(gold),
        "facts": facts_out,
        "stage_hits": stage_hits,
        "pool_size": len(pool),
        "pool_ids": [c.chunk_id for c in pool],
        "fallbacks": planned.result.fallbacks,
        "latency_ms": {"dense": round(t_dense, 1), "sparse": round(t_sparse, 1), "rrf": round(t_fuse, 2),
                       "planned_pool": round(t_pool, 1)},
        "candidate_counts": {"dense": len(dense_all), "sparse": len(sparse_all), "exact": len(exact_all),
                             "fused": len(fused), "pool": len(pool)},
    }


# ---------------------------------------------------------------------------
# Joining a recorded end-to-end run
# ---------------------------------------------------------------------------

def load_trace(db: Path, trace_id: str) -> dict:
    import sqlite3
    c = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True, timeout=30)
    row = c.execute("SELECT spans_json, mcp_decision_json, blocked FROM traces WHERE trace_id=?", (trace_id,)).fetchone()
    if not row:
        return {}
    return {"spans": json.loads(row[0] or "{}"), "mcp": json.loads(row[1]) if row[1] else {}, "blocked": bool(row[2])}


def _span(trace: dict, name: str) -> dict:
    return ((trace.get("spans") or {}).get(name) or {}).get("data") or {}


def join_run(ctx, item: dict, row: dict, trace: dict, gold: set[str], per_fact: list[set[str]]) -> dict:
    """Facts about the recorded end-to-end run of this question."""
    retr, rer, gen = _span(trace, "retrieval"), _span(trace, "rerank"), _span(trace, "generation")
    og = _span(trace, "guardrail_output")
    ev = (_span(trace, "evaluation").get("metrics") or {})
    plan = (retr.get("planning") or {})
    pre = list(rer.get("pre_order") or retr.get("chunk_ids") or [])
    post = list(rer.get("post_order") or [])
    prompt = gen.get("prompt") or ""
    fallbacks = list(rer.get("fallbacks") or [])

    def covered(ids: list[str]) -> float:
        if not per_fact:
            return 0.0
        return sum(1 for g in per_fact if g and any(i in g for i in ids)) / len(per_fact)

    cited = [s.get("chunk_id") for s in (row.get("sources") or [])] if isinstance(row.get("sources"), list) else []
    rec = {
        "rerank": {
            "candidates_in": rer.get("candidates_in"), "scored": rer.get("scored"),
            "latency_ms": rer.get("latency_ms"), "fallbacks": fallbacks,
            "acted": bool(rer) and not fallbacks,
            "gold_rank_before": L.ranks_of(pre, gold), "gold_rank_after": L.ranks_of(post, gold),
        },
        "pre_rerank_fact_coverage": covered(pre),
        "final_context_fact_coverage": covered(post),
        "final_context_ids": post,
        "final_context_size": len(post),
        "prompt_chars": len(prompt), "prompt_tokens_est": int(len(prompt) / CHARS_PER_TOKEN),
        "prompt_over_window": len(prompt) / CHARS_PER_TOKEN > GENERATOR_WINDOW - 400,
        "context_guard": (plan.get("guardrail") or {}).get("dropped"),
        "context_guard_flagged": (plan.get("guardrail") or {}).get("flagged"),
        "output_guard": {"action": og.get("action"), "reason": og.get("reason")},
        "evaluation_status": ev.get("evaluation_status"),
        "evaluation_error": (ev.get("evaluation_error") or "")[:160] or None,
        "mcp": {"allow": not trace.get("blocked", False), "reason": (trace.get("mcp") or {}).get("reason")},
        "generated_answer_preview": (gen.get("answer") or "")[:240],
        "final_answer_preview": (row.get("answer") or "")[:240],
        "answer_correct": row.get("answer_correct"), "abstained": row.get("abstained"),
        "false_abstention": row.get("false_abstention"), "hallucinated": row.get("hallucinated_answer"),
        "citation_precision": row.get("citation_precision"), "citation_recall": row.get("citation_recall"),
        "answer_fact_recall": row.get("answer_fact_recall"),
        "wall_ms": row.get("wall_ms"),
    }
    return rec


def classify_failure(item: dict, audit: dict, stage: Optional[dict], run: Optional[dict]) -> Optional[dict]:
    """Root-cause class for a question the recorded run got wrong (None when it passed).

    Ordered so each class is the FIRST thing that explains the failure: a question is only
    called a retrieval miss when its evidence was indexed, answerable and genuinely absent from
    the candidates the pipeline went on to use.
    """
    if run is None:
        return None
    answerable = bool(item.get("answerable", True))
    if answerable:
        if run["answer_correct"]:
            return None
        if not audit["gold_ok"]:
            return {"class": "GOLD_PROBLEM", "detail": audit["gold_problem"]}
        # --- a refusal of an answerable question
        if run["abstained"]:
            mcp, ev = run["mcp"], run["evaluation_status"]
            if not run["mcp"]["allow"] and mcp["reason"] == "evaluation_failed":
                return {"class": "FALSE_REFUSAL_JUDGE_FAILED",
                        "detail": f"gate fail-closed on judge failure: {run['evaluation_error']}"}
            if not run["mcp"]["allow"]:
                return {"class": "FALSE_REFUSAL_GATE", "detail": mcp["reason"]}
            if run["final_context_fact_coverage"] < 1.0:
                return {"class": "REFUSAL_EVIDENCE_NOT_IN_CONTEXT", "detail": "pipeline abstained; gold not in final context"}
            return {"class": "REFUSAL_PIPELINE_ABSTAIN", "detail": "pipeline abstained although gold was in context"}
        # --- an answer was given
        if run["pre_rerank_fact_coverage"] < 1.0:
            loss = (stage or {}).get("facts") or []
            kinds = sorted({f["loss_stage"] for f in loss if f["loss_stage"] not in ("in_pool_top5", "in_pool_6_10", "in_pool_11_plus")})
            return {"class": "RETRIEVAL_MISS", "detail": "gold not in pre-rerank candidates" + (f" ({', '.join(kinds)})" if kinds else "")}
        if run["final_context_fact_coverage"] < 1.0:
            why = run["rerank"]["fallbacks"] or ["rerank acted"]
            return {"class": "LOST_AFTER_CANDIDATES", "detail": "gold in candidates, absent from final context; rerank: " + ",".join(why)}
        return {"class": "GENERATION_OR_SCORER", "detail": "gold in final context; answer failed string check (needs manual adjudication)"}
    # --- unanswerable
    if run["abstained"] or not run["hallucinated"]:
        return None
    if (run["final_answer_preview"] or "").startswith("[withheld"):
        return {"class": "OUTPUT_GUARD_ARTIFACT", "detail": "abstention rewritten to '[withheld: system instructions]'"}
    return {"class": "ANSWERED_UNANSWERABLE", "detail": "answered without sufficient evidence (needs manual adjudication)"}


# ---------------------------------------------------------------------------
# Aggregation / report
# ---------------------------------------------------------------------------

def _mean(xs: list[float]) -> Optional[float]:
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 4) if xs else None


def stage_metrics(ctx, records: list[dict]) -> dict:
    """Aggregate retrieval metrics per stage over the answerable questions."""
    from app.services.evaluation.quality_eval import score_retrieval

    out: dict[str, Any] = {}
    stage_lists = {
        "dense": lambda r: None, "sparse": lambda r: None, "rrf": lambda r: None,
        "pool": lambda r: r["stages"]["pool_ids"],
    }
    # hit@K / best-rank from the traced ranks; MRR / nDCG / precision from the pool ranking
    for name in ("dense", "sparse", "rrf", "pool"):
        rows = [r["stages"]["stage_hits"][name] for r in records if r.get("stages")]
        out[name] = {f"hit@{k}": _mean([float(x[f"hit@{k}"]) for x in rows]) for k in KS}
        ranks = [x["best_rank"] for x in rows]
        out[name]["mrr@10"] = _mean([1.0 / x if x and x <= 10 else 0.0 for x in ranks])
        out[name]["not_in_top20"] = sum(1 for x in ranks if x is None or x > 20)
    pool_scores = {k: defaultdict(list) for k in KS}
    for r in records:
        if not r.get("stages"):
            continue
        ranked = [c for c in (ctx.view.chunk(i) for i in r["stages"]["pool_ids"]) if c is not None]
        for k in KS:
            s = score_retrieval(r["item"]["facts"], ranked, ctx.corpus, k)
            for m in ("mrr", "ndcg", "precision", "recall", "fact_coverage"):
                if m in s:
                    pool_scores[k][m].append(s[m])
    out["pool_detail"] = {str(k): {m: _mean(v) for m, v in d.items()} for k, d in pool_scores.items()}
    return out


def render_markdown(label: str, ctx, records: list[dict], metrics: dict, causes: Counter, cause_rows: list[dict]) -> str:
    L_ = [f"# Retrieval diagnostics: {label}", "",
          f"- collection `{ctx.collection}`, {len(ctx.corpus)} chunks, {len(records)} questions "
          f"({sum(1 for r in records if r['item'].get('answerable', True))} answerable)",
          f"- production candidate depth {POOL_DEPTH} per source, sources searched {DEEP} deep for attribution",
          ""]
    audits = [r["gold"] for r in records if r["item"].get("answerable", True)]
    bad = [(r["item"]["id"], r["gold"]["gold_problem"]) for r in records if r["item"].get("answerable", True) and not r["gold"]["gold_ok"]]
    L_ += ["## Gold evidence soundness", "",
           f"- answerable questions with every fact indexed and the answer present in an anchor chunk: "
           f"**{sum(1 for a in audits if a['gold_ok'])}/{len(audits)}**",
           f"- problems: {bad if bad else 'none'}", ""]
    L_ += ["## Retrieval by stage (answerable questions; hit = any gold chunk in top K)", "",
           "| stage | hit@5 | hit@10 | hit@20 | MRR@10 | gold not in top 20 |", "|---|---|---|---|---|---|"]
    for name in ("dense", "sparse", "rrf", "pool"):
        m = metrics[name]
        L_.append(f"| {name} | {m['hit@5']} | {m['hit@10']} | {m['hit@20']} | {m['mrr@10']} | {m['not_in_top20']} |")
    L_ += ["", "## Production candidate pool (what the reranker receives)", "",
           "| K | MRR | nDCG | precision | recall | fact coverage |", "|---|---|---|---|---|---|"]
    for k, d in metrics["pool_detail"].items():
        L_.append(f"| {k} | {d.get('mrr')} | {d.get('ndcg')} | {d.get('precision')} | {d.get('recall')} | {d.get('fact_coverage')} |")
    if causes:
        L_ += ["", "## Root cause of every failed question in the recorded run", "", "| cause | questions |", "|---|---|"]
        for cls, n in causes.most_common():
            L_.append(f"| {cls} | {n} |")
        L_ += ["", "| id | category | cause | detail |", "|---|---|---|---|"]
        for r in cause_rows:
            L_.append(f"| {r['id']} | {r['category']} | {r['class']} | {r['detail'][:150]} |")
    return "\n".join(L_) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, required=True, help="COPY of the data dir to search")
    ap.add_argument("--collection", default=L.DEFAULT_COLLECTION)
    ap.add_argument("--items", nargs="+", type=Path, default=[L.DEFAULT_ITEMS])
    ap.add_argument("--baseline-run", type=Path, default=None, help="end-to-end results JSON to join")
    ap.add_argument("--baseline-data-dir", type=Path, default=None, help="data dir holding that run's traces")
    ap.add_argument("--label", default="diagnostics")
    ap.add_argument("--out-dir", type=Path, default=BACKEND / "benchmarks" / "ai_collection" / "results" / "diagnostics")
    ap.add_argument("--embed-cache", type=Path, default=BACKEND / "benchmarks" / "ai_collection" / "work" / "embed_cache.sqlite")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    ctx = L.open_context(args.data_dir, args.collection, args.items, embed_cache=args.embed_cache)
    items = ctx.items[: args.limit] if args.limit else ctx.items
    rows = {}
    if args.baseline_run:
        rows = {r["id"]: r for r in json.loads(args.baseline_run.read_text(encoding="utf-8"))["rows"]}
    trace_db = (args.baseline_data_dir or args.data_dir) / "metadata.db"

    records: list[dict] = []
    t_start = time.perf_counter()
    for n, item in enumerate(items, start=1):
        answerable = bool(item.get("answerable", True))
        rec: dict[str, Any] = {"item": {k: item[k] for k in ("id", "category", "question", "answerable", "facts") if k in item}}
        rec["gold"] = L.audit_gold(item, ctx) if answerable else {"facts": [], "gold_ok": True, "gold_problem": None}
        if not answerable:
            terms = item.get("must_not_claim") or []
            from app.services.evaluation.quality_eval import contains, normalize
            rec["unanswerable_check"] = {t: sum(1 for c in ctx.corpus if contains(normalize(c.text), t)) for t in terms}
        gold, per_fact = _gold_ids(item, ctx)
        if answerable:
            rec["stages"] = trace_stages(ctx, item)
        run = None
        if item["id"] in rows:
            row = rows[item["id"]]
            trace = load_trace(trace_db, row.get("trace_id", ""))
            run = join_run(ctx, item, row, trace, gold, per_fact)
            rec["run"] = run
        cause = classify_failure(item, rec["gold"], rec.get("stages"), run)
        rec["root_cause"] = cause
        records.append(rec)
        print(f"[{n:2d}/{len(items)}] {item['id']:7s} {item['category']:13s} "
              f"{'pool@5=' + str(rec['stages']['stage_hits']['pool']['hit@5']) if answerable else 'unanswerable':18s} "
              f"{cause['class'] if cause else ''}", flush=True)

    metrics = stage_metrics(ctx, [r for r in records if r["item"].get("answerable", True)])
    causes = Counter(r["root_cause"]["class"] for r in records if r["root_cause"])
    cause_rows = [{"id": r["item"]["id"], "category": r["item"]["category"], **r["root_cause"]} for r in records if r["root_cause"]]

    args.out_dir.mkdir(parents=True, exist_ok=True)
    out_json = args.out_dir / f"{args.label}.json"
    out_json.write_text(json.dumps({
        "label": args.label, "collection": ctx.collection, "n_chunks": len(ctx.corpus),
        "settings": {k: getattr(ctx.settings, k, None) for k in (
            "retrieval_strategy", "retrieval_candidate_k", "rrf_k", "rerank_input_k", "top_k", "chunk_size",
            "chunk_overlap", "rerank_backend", "rerank_timeout_ms", "dedup_enabled", "parent_expansion_enabled")},
        "stage_metrics": metrics, "root_causes": dict(causes), "records": records,
        "elapsed_s": round(time.perf_counter() - t_start, 1),
    }, indent=1, default=str), encoding="utf-8")
    (args.out_dir / f"{args.label}.md").write_text(render_markdown(args.label, ctx, records, metrics, causes, cause_rows), encoding="utf-8")
    print(f"\nwrote {out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
