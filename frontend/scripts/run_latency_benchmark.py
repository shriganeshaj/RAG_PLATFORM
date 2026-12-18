"""
CLI: stage-level latency benchmark for the retrieval pipeline.

Complements `run_retrieval_eval.py` (which answers "is the ranking good?") by
answering "where does the time go, and how bad is the tail?". Runs against the
REAL stores and the real embedding endpoint, so the numbers are this
deployment's, not a simulation's.

Usage (from backend/):
    # baseline, retrieval only
    python scripts/run_latency_benchmark.py --collection coll_abc --repeat 5

    # take the questions from an existing benchmark dataset
    python scripts/run_latency_benchmark.py --dataset benchmarks/your.json

    # include the reranker (one LLM call per query) and generation (another)
    python scripts/run_latency_benchmark.py --dataset ... --rerank --generation

    # A/B two configurations in one run — this is how the partitioned-index
    # numbers in the report were produced.
    python scripts/run_latency_benchmark.py --dataset ... --compare partitioning

    # persist for a later before/after diff
    python scripts/run_latency_benchmark.py --dataset ... --report-json before.json
    python scripts/run_latency_benchmark.py --dataset ... --baseline before.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.core.llm_client import _embed_query_cached  # noqa: E402
from app.db.metadata_store import get_metadata_store  # noqa: E402
from app.db.vector_store import ChromaVectorStore, hnsw_metadata  # noqa: E402
from app.models.schemas import RetrievalStrategy  # noqa: E402
from app.services.evaluation.latency_bench import (  # noqa: E402
    LatencyCollector,
    LatencyReport,
    format_comparison,
    format_latency_table,
)
from app.services.retrieval.retrieval_cache import reset_caches  # noqa: E402
from app.services.retrieval.retrieval_service import RetrievalService  # noqa: E402

DEFAULT_QUERIES = [
    "What is the main topic of this document?",
    "Summarize the key findings.",
    "Which sections discuss implementation details?",
    "What are the stated limitations?",
    "How is the evaluation performed?",
]


def load_queries(args) -> list[tuple[str, str]]:
    """(question, collection_id) pairs from a dataset file or from --collection."""
    if args.dataset:
        path = Path(args.dataset)
        raw = path.read_text(encoding="utf-8")
        records = (
            [json.loads(line) for line in raw.splitlines() if line.strip()]
            if path.suffix == ".jsonl" else json.loads(raw)
        )
        pairs = [
            (r["question"], args.collection or r["collection_id"])
            for r in records if r.get("question")
        ]
        if pairs:
            return pairs
    if not args.collection:
        raise SystemExit("Provide --collection or a --dataset containing collection_id.")
    return [(q, args.collection) for q in DEFAULT_QUERIES]


def build_service(settings, partitioned: bool) -> RetrievalService:
    """A retrieval service over a store with partitioning forced on or off.

    Constructed explicitly rather than via the app singleton so `--compare
    partitioning` can hold everything else identical and vary only the index
    layout — otherwise the comparison would be measuring two processes, not two
    layouts.
    """
    store = ChromaVectorStore(
        settings.chroma_db_dir, hnsw_metadata(settings),
        partitioned=partitioned, default_embedding_version=settings.embedding_version,
    )
    return RetrievalService(store, get_metadata_store(), settings=settings)


def run(
    label: str, service: RetrievalService, queries: list[tuple[str, str]], args,
    reranker=None, generation=None,
) -> LatencyReport:
    collector = LatencyCollector(label)
    settings = get_settings()
    strategy = RetrievalStrategy(args.strategy)

    for _ in range(args.repeat):
        for question, collection_id in queries:
            if args.no_cache:
                # Both the query-embedding LRU and the retrieval/rerank caches
                # are cleared, so every iteration measures a COLD path. Without
                # this, repeat runs report the cache's latency rather than the
                # pipeline's, which flatters the numbers and hides regressions.
                _embed_query_cached.cache_clear()
                reset_caches()
            try:
                with collector.measure("total"):
                    with collector.measure("retrieval_total"):
                        result = service.retrieve_multimodal(
                            query=question, collection_id=collection_id,
                            top_k=args.top_k, strategy=strategy,
                        )
                    for stage, milliseconds in (result.timings or {}).items():
                        if stage != "retrieval_total":
                            collector.record(stage, milliseconds)
                    collector.count("chunks", len(result.chunks))
                    for name, value in (result.stats or {}).items():
                        if isinstance(value, (int, float)):
                            collector.count(name, value)
                    collector.count("cache_hit", 1.0 if result.cache_hit else 0.0)
                    collector.count("fallbacks", len(result.fallbacks))

                    chunks = result.chunks
                    if reranker is not None:
                        with collector.measure("rerank"):
                            chunks = reranker.rerank(question, chunks, top_k=settings.top_k)
                        stats = getattr(reranker, "last_stats", None)
                        if stats is not None:
                            collector.count("rerank_candidates", stats.candidates_in)
                            collector.count("rerank_scored", stats.scored)

                    if generation is not None:
                        with collector.measure("generation"):
                            generation.generate(question, chunks)
                collector.query_done()
            except Exception as exc:  # noqa: BLE001 — a benchmark reports failures
                collector.error()
                print(f"  ! {question[:60]!r}: {type(exc).__name__}: {exc}")

    return collector.report()


def main() -> int:
    parser = argparse.ArgumentParser(description="Retrieval latency benchmark (P50/P90/P95/P99).")
    parser.add_argument("--collection", help="Collection id to query.")
    parser.add_argument("--dataset", help="Benchmark JSON/JSONL to take questions from.")
    parser.add_argument("--repeat", type=int, default=3, help="Passes over the query set.")
    parser.add_argument("--top-k", type=int, default=20)
    parser.add_argument(
        "--strategy", default=RetrievalStrategy.HYBRID_RRF.value,
        choices=[s.value for s in RetrievalStrategy],
    )
    parser.add_argument("--rerank", action="store_true", help="Include the rerank stage.")
    parser.add_argument("--generation", action="store_true", help="Include LLM generation.")
    parser.add_argument(
        "--no-cache", action="store_true",
        help="Clear the query-embedding and retrieval caches before every query "
             "(measures the COLD path).",
    )
    parser.add_argument(
        "--compare", choices=["partitioning"],
        help="Run the same queries under two configurations and print the delta.",
    )
    parser.add_argument("--report-json", help="Write the report(s) as JSON.")
    parser.add_argument("--baseline", help="A previous --report-json to diff against.")
    parser.add_argument("--label", default="current")
    args = parser.parse_args()

    settings = get_settings()
    queries = load_queries(args)
    print(f"{len(queries)} query/queries x {args.repeat} repeat(s), top_k={args.top_k}, "
          f"strategy={args.strategy}\n")

    reranker = generation_service = None
    if args.rerank:
        from app.api.deps import get_reranker_service
        reranker = get_reranker_service()
    if args.generation:
        from app.api.deps import get_generation_service
        generation_service = get_generation_service()

    reports: list[LatencyReport] = []
    if args.compare == "partitioning":
        for label, partitioned in (("legacy-filtered", False), ("partitioned", True)):
            service = build_service(settings, partitioned)
            reports.append(run(label, service, queries, args, reranker, generation_service))
        print(format_latency_table(reports[0]))
        print()
        print(format_latency_table(reports[1]))
        print()
        print(format_comparison(reports[0], reports[1]))
    else:
        service = build_service(settings, settings.vector_index_partitioned)
        report = run(args.label, service, queries, args, reranker, generation_service)
        reports.append(report)
        print(format_latency_table(report))
        if args.baseline:
            baseline = LatencyReport(**json.loads(Path(args.baseline).read_text(encoding="utf-8"))[0])
            print()
            print(format_comparison(baseline, report))

    if args.report_json:
        Path(args.report_json).write_text(
            json.dumps([r.model_dump() for r in reports], indent=2), encoding="utf-8"
        )
        print(f"\nWrote {args.report_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
