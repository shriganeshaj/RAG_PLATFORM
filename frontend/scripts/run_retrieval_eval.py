"""
CLI: benchmark retrieval strategies against a QA dataset.

Usage (from backend/):
    python scripts/run_retrieval_eval.py --dataset benchmarks/sample_benchmark.json
    python scripts/run_retrieval_eval.py --dataset <path> --strategies dense hybrid_rrf --k 5
    python scripts/run_retrieval_eval.py --dataset <path> --report-json out.json --report-md out.md

This runs against the REAL vector + metadata stores and the embedding
endpoint (it must reach them, and the collection must already be ingested).
The metrics themselves are deterministic given the same indexed data.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Make `app...` importable when run as a loose script from backend/.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.api.deps import (  # noqa: E402
    get_query_rewriter_service,
    get_reranker_service,
    get_retrieval_service,
)
from app.models.schemas import RetrievalStrategy  # noqa: E402
from app.services.evaluation.retrieval_eval import (  # noqa: E402
    BenchmarkItem,
    collect_contexts,
    compare_strategies,
    evaluate_strategy,
    format_comparison_table,
)

ALL_STRATEGIES = [s.value for s in RetrievalStrategy]


def load_dataset(path: str) -> list[BenchmarkItem]:
    """Load a benchmark from .json (list) or .jsonl (one object per line)."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Benchmark dataset not found: {path}")
    raw = p.read_text(encoding="utf-8")
    if p.suffix == ".jsonl":
        records = [json.loads(line) for line in raw.splitlines() if line.strip()]
    else:
        records = json.loads(raw)
        if not isinstance(records, list):
            raise ValueError("JSON benchmark must be a list of items.")
    return [BenchmarkItem(**rec) for rec in records]


def main() -> int:
    parser = argparse.ArgumentParser(description="Retrieval strategy benchmark.")
    parser.add_argument("--dataset", required=True, help="Path to .json or .jsonl benchmark.")
    parser.add_argument(
        "--strategies", nargs="+", default=ALL_STRATEGIES, choices=ALL_STRATEGIES,
        help="Strategies to compare (default: all).",
    )
    parser.add_argument("--k", type=int, default=5, help="Retrieval cutoff k (default: 5).")
    parser.add_argument("--report-json", help="Optional path to write the full report as JSON.")
    parser.add_argument("--report-md", help="Optional path to write a Markdown report.")
    parser.add_argument(
        "--per-query", action="store_true", help="Include per-query rows in JSON/MD output."
    )
    parser.add_argument(
        "--rerank", action="store_true",
        help="Also evaluate each strategy WITH reranking (adds '+rerank' rows for before/after).",
    )
    parser.add_argument(
        "--rewrite", action="store_true",
        help="Also evaluate each strategy WITH query rewriting (adds '+rewrite' rows).",
    )
    parser.add_argument(
        "--ragas", action="store_true",
        help="Also score each strategy with the RAGAS framework and print a "
             "side-by-side comparison (needs: pip install -r requirements/eval.txt, "
             "and an 'answer' field on each benchmark item).",
    )
    args = parser.parse_args()

    items = load_dataset(args.dataset)
    print(f"Loaded {len(items)} benchmark items from {args.dataset}\n")

    service = get_retrieval_service()
    strategies = [RetrievalStrategy(s) for s in args.strategies]
    reports = compare_strategies(
        service, items, strategies, args.k, include_per_query=args.per_query
    )

    if args.rewrite:
        rewriter = get_query_rewriter_service()
        for s in strategies:
            reports.append(
                evaluate_strategy(
                    service, items, s, args.k,
                    include_per_query=args.per_query,
                    rewriter=rewriter,
                    label=f"{s.value}+rewrite",
                )
            )

    if args.rerank:
        reranker = get_reranker_service()
        for s in strategies:
            reports.append(
                evaluate_strategy(
                    service, items, s, args.k,
                    include_per_query=args.per_query,
                    reranker=reranker,
                    label=f"{s.value}+rerank",
                )
            )

    table = format_comparison_table(reports)
    print(table)

    if args.ragas:
        _run_ragas_comparison(service, items, strategies, args.k)

    if args.report_json:
        Path(args.report_json).write_text(
            json.dumps([r.model_dump() for r in reports], indent=2), encoding="utf-8"
        )
        print(f"\nWrote JSON report -> {args.report_json}")

    if args.report_md:
        Path(args.report_md).write_text(_markdown(reports, args.k), encoding="utf-8")
        print(f"Wrote Markdown report -> {args.report_md}")

    return 0


def _run_ragas_comparison(service, items, strategies, k: int) -> None:
    """For each strategy, score the SAME retrievals with RAGAS and print our
    in-house retrieval metrics next to the framework's."""
    from app.services.evaluation.ragas_eval import ragas_available, run_ragas_retrieval

    if not ragas_available():
        print("\n[--ragas] RAGAS not installed. Run: pip install -r requirements/eval.txt")
        return

    graded = [it for it in items if it.answer]
    if not graded:
        print("\n[--ragas] Skipped: no benchmark items have an 'answer' (ground_truth) field.")
        return
    if len(graded) < len(items):
        print(f"\n[--ragas] Using {len(graded)}/{len(items)} items that have an 'answer'.")

    questions = [it.question for it in graded]
    ground_truths = [it.answer for it in graded]

    print("\n=== In-house vs RAGAS (retrieval quality) ===")
    header = f"{'strategy':<18}{'ours:precision@'+str(k):>18}{'ragas:ctx_precision':>22}{'ours:recall@'+str(k):>16}{'ragas:ctx_recall':>20}"
    print(header)
    print("-" * len(header))

    from app.services.evaluation.retrieval_eval import evaluate_strategy

    for s in strategies:
        ours = evaluate_strategy(service, graded, s, k).mean_metrics
        contexts = collect_contexts(service, graded, s, k)
        try:
            r = run_ragas_retrieval(questions, contexts, ground_truths)
        except Exception as exc:  # noqa: BLE001 — report, don't crash the whole run
            print(f"{s.value:<18}  RAGAS failed: {exc}")
            continue
        print(
            f"{s.value:<18}{ours['precision']:>18.4f}{r.get('context_precision', float('nan')):>22.4f}"
            f"{ours['recall']:>16.4f}{r.get('context_recall', float('nan')):>20.4f}"
        )
    print("\nNote: our precision/recall use known-relevant DOCUMENT ids (rank-based);")
    print("RAGAS context_precision/recall are LLM-judged on the context CONTENT vs the")
    print("ground-truth answer. They measure retrieval quality differently but should")
    print("correlate — divergence points to metric or data issues worth investigating.")


def _markdown(reports, k: int) -> str:
    from app.services.evaluation.retrieval_eval import METRIC_KEYS

    head = "| strategy | " + " | ".join(f"{m}@{k}" for m in METRIC_KEYS) + " |"
    sep = "|" + "---|" * (len(METRIC_KEYS) + 1)
    rows = [
        "| " + r.strategy + " | "
        + " | ".join(f"{r.mean_metrics[m]:.4f}" for m in METRIC_KEYS) + " |"
        for r in reports
    ]
    n = reports[0].num_queries if reports else 0
    return "# Retrieval Benchmark\n\n" + "\n".join([head, sep, *rows]) + f"\n\n_Queries evaluated: {n}_\n"


if __name__ == "__main__":
    raise SystemExit(main())
