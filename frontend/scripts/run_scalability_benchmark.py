"""
CLI: how retrieval latency behaves as the corpus grows.

Answers the §G question — 1, 10, 100, 1,000 documents and 10,000+ chunks — for
BOTH index layouts, so the claim that partitioning removed the linear-scan
behaviour is demonstrated across sizes rather than asserted from one corpus.

Honesty about the method, because it changes how the numbers should be read:

  * Vectors are SYNTHETIC (deterministic pseudo-random, seeded per chunk id).
    Embedding 10,000 real chunks would cost 10,000 calls to a remote endpoint
    and days of wall-clock, and would measure that endpoint rather than the
    index. Synthetic vectors of the right dimension exercise the identical
    HNSW/SQLite code paths, which is what "does retrieval scale?" is asking.
  * The query-embedding network call is therefore NOT included here. It is a
    fixed per-query cost (measured separately at ~180-260 ms P95 on this
    deployment) that does not vary with corpus size, so including it would only
    add a constant to every row and flatten the curve being measured.
  * Text is synthetic too, so the BM25 numbers show FTS5 index scaling, not
    real-corpus term distributions.

Everything is written to a temporary directory and removed afterwards; the real
index is never touched.

Usage (from backend/):
    python scripts/run_scalability_benchmark.py
    python scripts/run_scalability_benchmark.py --sizes 1 10 100 1000 --chunks-per-doc 12
    python scripts/run_scalability_benchmark.py --layouts partitioned
    python scripts/run_scalability_benchmark.py --report-json scale.json
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.db.metadata_store import MetadataStore  # noqa: E402
from app.db.vector_store import ChromaVectorStore, hnsw_metadata  # noqa: E402
from app.models.schemas import Chunk, RetrievalStrategy  # noqa: E402
from app.services.evaluation.latency_bench import LatencyCollector  # noqa: E402
from app.services.retrieval.retrieval_cache import reset_caches  # noqa: E402
from app.services.retrieval.retrieval_service import RetrievalService  # noqa: E402

#: Each (layout, size) run gets its OWN collection id, and the process-wide
#: caches are reset between runs. Without both, the retrieval cache serves the
#: first corpus's results to every later one — the benchmark then measures the
#: cache and reports a flat line regardless of corpus size, which is exactly the
#: kind of flattering-but-wrong number this suite exists to avoid.
COLLECTION_PREFIX = "coll_scale_bench"
WORDS = [
    "system", "retrieval", "vector", "index", "document", "latency", "throughput",
    "embedding", "query", "context", "evidence", "citation", "grounding", "tenant",
    "partition", "cluster", "threshold", "baseline", "pipeline", "evaluation",
]


def synthetic_vector(seed: int, dimension: int) -> list[float]:
    """A deterministic unit vector. Seeded per chunk so a rerun of the benchmark
    builds the identical corpus and the numbers are comparable across runs."""
    rng = np.random.default_rng(seed)
    vector = rng.standard_normal(dimension).astype("float32")
    return (vector / np.linalg.norm(vector)).tolist()


def synthetic_text(seed: int) -> str:
    rng = np.random.default_rng(seed)
    return " ".join(WORDS[i] for i in rng.integers(0, len(WORDS), size=60))


def build_corpus(
    workdir: Path, settings, documents: int, chunks_per_doc: int, partitioned: bool,
    collection_id: str,
) -> tuple[ChromaVectorStore, MetadataStore, int]:
    vectors = ChromaVectorStore(
        str(workdir / "chroma"), hnsw_metadata(settings),
        partitioned=partitioned, default_embedding_version=settings.embedding_version,
    )
    metadata = MetadataStore(str(workdir / "meta.db"))
    dimension = settings.embedding_dim

    total = 0
    for document_index in range(documents):
        document_id = f"doc_{document_index:05d}"
        chunks, embeddings = [], []
        for chunk_index in range(chunks_per_doc):
            seed = document_index * 10_000 + chunk_index
            chunks.append(Chunk(
                chunk_id=f"chunk_{seed:09d}",
                document_id=document_id,
                collection_id=collection_id,
                page_number=chunk_index // 4 + 1,
                text=synthetic_text(seed),
                node_index=chunk_index,
                section_path=f"Section {chunk_index // 4 + 1}",
            ))
            embeddings.append(synthetic_vector(seed, dimension))
        vectors.add(chunks, embeddings, settings.embedding_version)
        metadata.add_chunks_to_fts(chunks)
        metadata.add_nodes(chunks)
        total += len(chunks)
    return vectors, metadata, total


def measure(
    service: RetrievalService, query_vector: list[float], queries: int, top_k: int,
    collection_id: str,
) -> dict:
    """Time the retrieval pipeline with the query embedding stubbed out.

    `_embed` is replaced rather than mocked at the network layer so the timing
    excludes the fixed remote-embedding cost while still exercising the real
    fusion, expansion, dedup and hydration path.
    """
    collector = LatencyCollector("scale")
    service._embed = lambda query, timings: query_vector  # noqa: SLF001 — see docstring
    reset_caches()

    for index in range(queries):
        with collector.measure("retrieval_total"):
            result = service.retrieve_multimodal(
                query=synthetic_text(900_000 + index),
                collection_id=collection_id,
                top_k=top_k,
                strategy=RetrievalStrategy.HYBRID_RRF,
            )
        for stage, milliseconds in (result.timings or {}).items():
            if stage != "retrieval_total":
                collector.record(stage, milliseconds)
        collector.query_done()
    return collector.report().model_dump()


def main() -> int:
    parser = argparse.ArgumentParser(description="Retrieval scalability benchmark.")
    parser.add_argument("--sizes", type=int, nargs="+", default=[1, 10, 100, 1000],
                        help="Document counts to test.")
    parser.add_argument("--chunks-per-doc", type=int, default=12)
    parser.add_argument("--queries", type=int, default=15, help="Queries per size.")
    parser.add_argument("--top-k", type=int, default=20)
    parser.add_argument("--layouts", nargs="+", default=["legacy-filtered", "partitioned"],
                        choices=["legacy-filtered", "partitioned"])
    parser.add_argument("--report-json")
    args = parser.parse_args()

    settings = get_settings()
    rows: list[dict] = []
    query_vector = synthetic_vector(777_777, settings.embedding_dim)

    header = (
        f"{'layout':<17}{'docs':>7}{'chunks':>9}{'build_s':>10}"
        f"{'vec_p50':>10}{'vec_p95':>10}{'bm25_p95':>10}{'total_p50':>11}{'total_p95':>11}"
    )
    print(header)
    print("-" * len(header))

    for layout in args.layouts:
        partitioned = layout == "partitioned"
        for documents in args.sizes:
            workdir = Path(tempfile.mkdtemp(prefix="ragscale_"))
            collection_id = f"{COLLECTION_PREFIX}_{layout.replace('-', '_')}_{documents}"
            try:
                started = time.perf_counter()
                vectors, metadata, chunks = build_corpus(
                    workdir, settings, documents, args.chunks_per_doc, partitioned,
                    collection_id,
                )
                build_seconds = time.perf_counter() - started

                service = RetrievalService(vectors, metadata, settings=settings)
                report = measure(
                    service, query_vector, args.queries, args.top_k, collection_id
                )
                stages = {s["stage"]: s for s in report["stages"]}

                def get(stage: str, field: str) -> float:
                    return stages.get(stage, {}).get(field, float("nan"))

                row = {
                    "layout": layout,
                    "documents": documents,
                    "chunks": chunks,
                    "build_seconds": round(build_seconds, 2),
                    "vector_p50_ms": get("vector_search", "p50_ms"),
                    "vector_p95_ms": get("vector_search", "p95_ms"),
                    "bm25_p95_ms": get("bm25_search", "p95_ms"),
                    "total_p50_ms": get("retrieval_total", "p50_ms"),
                    "total_p95_ms": get("retrieval_total", "p95_ms"),
                }
                rows.append(row)
                print(
                    f"{layout:<17}{documents:>7}{chunks:>9}{build_seconds:>10.1f}"
                    f"{row['vector_p50_ms']:>10.1f}{row['vector_p95_ms']:>10.1f}"
                    f"{row['bm25_p95_ms']:>10.1f}{row['total_p50_ms']:>11.1f}"
                    f"{row['total_p95_ms']:>11.1f}"
                )
            finally:
                # Chroma keeps a SQLite handle open; on Windows the rmtree can
                # lose the race with the GC, and a benchmark must not fail on
                # its own cleanup.
                shutil.rmtree(workdir, ignore_errors=True)

    print("\nNote: vectors and text are synthetic (see the module docstring); the")
    print("remote query-embedding call is excluded because it is a fixed per-query")
    print("cost that does not vary with corpus size.")

    if args.report_json:
        Path(args.report_json).write_text(json.dumps(rows, indent=2), encoding="utf-8")
        print(f"\nWrote {args.report_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
