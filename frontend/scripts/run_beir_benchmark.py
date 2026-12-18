"""
CLI: large-corpus retrieval benchmark on public BEIR datasets with human relevance labels.

Why this exists: the in-house 86-question benchmark is small and curated. BEIR
(Thakur et al., NeurIPS 2021) gives thousands of real documents and human-judged
query relevance (qrels), so the dense / sparse / hybrid / rerank comparison can be
made on a corpus nobody here wrote, and reproduced by anyone.

Everything goes through the platform's own code paths:
  * ingestion: IngestionService.ingest (parser, cleaner, chunker, BGE-M3 embeddings,
    partitioned Chroma index, SQLite FTS5) — one .txt file per BEIR document;
  * retrieval: RetrievalService.retrieve with an explicit RetrievalStrategy;
  * reranking: the production LLMReranker (RERANK_INPUT_K candidates -> top 10).

All stores are redirected to benchmarks/beir/work/<dataset>/ BEFORE the app is
imported, so the real data/ index is never read or written.

Metrics are computed at DOCUMENT level (chunks collapsed to their document, best
rank kept), which is how BEIR qrels are defined:
  * nDCG@10 uses the graded qrels (BEIR's headline metric, comparable to the paper);
  * Recall@k, Hit@k, MRR@10 treat any grade > 0 as relevant.

Usage (from backend/):
    python scripts/run_beir_benchmark.py ingest --dataset scifact
    python scripts/run_beir_benchmark.py eval   --dataset scifact
    python scripts/run_beir_benchmark.py eval   --dataset nfcorpus --no-rerank
    python scripts/run_beir_benchmark.py eval   --dataset scifact --limit 50   # quick smoke
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
BEIR_DIR = BACKEND / "benchmarks" / "beir"


def _isolate(dataset: str) -> Path:
    """Point every on-disk store at a per-dataset work dir. Must run before any app import."""
    work = BEIR_DIR / "work" / dataset
    work.mkdir(parents=True, exist_ok=True)
    env = {
        "CHROMA_DB_DIR": work / "chroma_db",
        "METADATA_DB_PATH": work / "metadata.db",
        "TRACE_LOG_PATH": work / "traces.jsonl",
        "UPLOAD_DIR": work / "uploads",
        "ASSETS_DIR": work / "assets",
        "SUMMARY_CACHE_PATH": work / "summary_cache.db",
        "SUMMARY_FAILURES_PATH": work / "summary_failures.jsonl",
    }
    for k, v in env.items():
        os.environ[k] = str(v)
    os.environ["TELEMETRY_DB_URL"] = "sqlite:///" + str(work / "telemetry.db").replace("\\", "/")
    # No third-party trace export from a benchmark run.
    os.environ["LANGFUSE_ENABLED"] = "false"
    sys.path.insert(0, str(BACKEND))
    return work


def _load(dataset: str):
    import pandas as pd

    root = BEIR_DIR / "data" / dataset
    corpus = pd.read_parquet(root / "corpus.parquet")
    queries = pd.read_parquet(root / "queries.parquet")
    qrels = pd.read_csv(root / "qrels_test.tsv", sep="\t", dtype=str)
    return corpus, queries, qrels


def _doc_id(beir_id: str) -> str:
    return f"beir_{beir_id}"


# ─── ingest ──────────────────────────────────────────────────────────────────

def cmd_ingest(args) -> int:
    work = _isolate(args.dataset)
    from app.api.deps import get_ingestion_service
    from app.db.metadata_store import get_metadata_store
    from app.models.schemas import Collection, Document, DocumentStatus

    corpus, _, _ = _load(args.dataset)
    if args.limit:
        corpus = corpus.head(args.limit)
    store = get_metadata_store()
    collection_id = f"beir_{args.dataset}"
    if store.get_collection(collection_id) is None:
        store.create_collection(Collection(id=collection_id, name=f"BEIR {args.dataset}"))

    files = work / "files"
    files.mkdir(exist_ok=True)
    service = get_ingestion_service()

    todo = []
    for row in corpus.itertuples(index=False):
        doc_id = _doc_id(str(row._0))
        existing = store.get_document(doc_id)
        if existing is not None and existing.status == DocumentStatus.READY:
            continue
        text = f"{(row.title or '').strip()}\n\n{(row.text or '').strip()}".strip()
        if not text:
            continue
        path = files / f"{row._0}.txt"
        path.write_text(text, encoding="utf-8")
        if existing is None:
            store.create_document(Document(
                id=doc_id, collection_id=collection_id, filename=f"{row._0}.txt",
                status=DocumentStatus.PROCESSING,
            ))
        todo.append((str(path), f"{row._0}.txt", doc_id))

    print(f"[{args.dataset}] {len(corpus)} documents, {len(todo)} to ingest "
          f"(workers={args.workers})", flush=True)
    t0 = time.time()
    done = failed = 0

    def run(item):
        path, filename, doc_id = item
        service.ingest(path, filename, doc_id, collection_id)
        return store.get_document(doc_id).status

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futures = [ex.submit(run, it) for it in todo]
        for fut in as_completed(futures):
            try:
                status = fut.result()
                done += status == DocumentStatus.READY
                failed += status != DocumentStatus.READY
            except Exception as exc:  # noqa: BLE001 — count and keep going
                failed += 1
                print(f"  ingest error: {exc}", flush=True)
            n = done + failed
            if n % 250 == 0 or n == len(todo):
                rate = n / max(time.time() - t0, 1e-9)
                print(f"  {n}/{len(todo)} ({rate:.1f} docs/s, {failed} failed)", flush=True)

    ready = [d for d in store.list_documents(collection_id) if d.status == DocumentStatus.READY]
    chunks = sum(d.chunk_count for d in ready)
    summary = {
        "dataset": args.dataset, "documents_ready": len(ready), "chunks": chunks,
        "failed_this_run": failed, "elapsed_s": round(time.time() - t0, 1),
    }
    (work / "ingest_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0 if failed == 0 else 1


# ─── metrics ─────────────────────────────────────────────────────────────────

def _metrics(ranked: list[str], grades: dict[str, int]) -> dict[str, float]:
    rel = {d for d, g in grades.items() if g > 0}

    def recall(k):
        return len(rel.intersection(ranked[:k])) / len(rel) if rel else 0.0

    def hit(k):
        return 1.0 if rel.intersection(ranked[:k]) else 0.0

    mrr = 0.0
    for i, d in enumerate(ranked[:10]):
        if d in rel:
            mrr = 1.0 / (i + 1)
            break
    # Graded nDCG@10 with linear gain, exactly as pytrec_eval / BEIR compute it.
    dcg = sum(grades.get(d, 0) / math.log2(i + 2) for i, d in enumerate(ranked[:10]))
    ideal = sorted(grades.values(), reverse=True)[:10]
    idcg = sum(g / math.log2(i + 2) for i, g in enumerate(ideal))
    return {
        "ndcg@10": dcg / idcg if idcg else 0.0,
        "recall@5": recall(5), "recall@10": recall(10),
        "hit@1": hit(1), "hit@5": hit(5), "hit@10": hit(10),
        "mrr@10": mrr,
    }


def _docs_from_chunks(chunks) -> list[str]:
    ranked, seen = [], set()
    for c in chunks:
        if c.document_id not in seen:
            seen.add(c.document_id)
            ranked.append(c.document_id)
    return ranked


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, math.ceil(p / 100 * len(s)) - 1))
    return s[idx]


# ─── eval ────────────────────────────────────────────────────────────────────

def cmd_eval(args) -> int:
    _isolate(args.dataset)
    from app.api.deps import get_reranker_service, get_retrieval_service
    from app.core.config import get_settings
    from app.db.metadata_store import get_metadata_store
    from app.models.schemas import DocumentStatus, RetrievalStrategy
    from app.services.retrieval.retrieval_cache import reset_caches

    settings = get_settings()
    corpus, queries, qrels = _load(args.dataset)
    collection_id = f"beir_{args.dataset}"
    store = get_metadata_store()
    ready = {d.id for d in store.list_documents(collection_id) if d.status == DocumentStatus.READY}
    if not ready:
        print("No ingested documents; run `ingest` first.")
        return 2

    qtext = dict(zip(queries["_id"].astype(str), queries["text"]))
    grades: dict[str, dict[str, int]] = {}
    for row in qrels.itertuples(index=False):
        grades.setdefault(str(row[0]), {})[_doc_id(str(row[1]))] = int(row[2])
    qids = sorted(q for q in grades if q in qtext)
    if args.limit:
        qids = qids[: args.limit]
    print(f"[{args.dataset}] {len(ready)} indexed documents, {len(qids)} test queries", flush=True)

    service = get_retrieval_service()
    reranker = get_reranker_service()
    rerank_k = int(getattr(settings, "rerank_input_k", 20) or 20)

    variants = [
        ("dense (BGE-M3 only)", RetrievalStrategy.DENSE, False),
        ("sparse (BM25 / FTS5 only)", RetrievalStrategy.SPARSE, False),
        ("hybrid RRF", RetrievalStrategy.HYBRID_RRF, False),
        ("hybrid weighted", RetrievalStrategy.HYBRID_WEIGHTED, False),
    ]
    if args.rerank_only:
        variants = [("hybrid RRF", RetrievalStrategy.HYBRID_RRF, False)]
    if not args.no_rerank:
        variants.append(("hybrid RRF + LLM rerank", RetrievalStrategy.HYBRID_RRF, True))

    results = []
    from app.core import llm_client

    for label, strategy, rerank in variants:
        # Every variant pays its own query-embedding round-trip: without clearing
        # the in-process LRU, later variants would report latency without it.
        reset_caches()
        llm_client._embed_query_cached.cache_clear()
        fetch = rerank_k if rerank else args.fetch_k

        def one(qid, strategy=strategy, rerank=rerank, fetch=fetch):
            t0 = time.perf_counter()
            chunks = service.retrieve(query=qtext[qid], collection_id=collection_id,
                                      top_k=fetch, strategy=strategy)
            t1 = time.perf_counter()
            rerank_ms = None
            if rerank:
                chunks = reranker.rerank(qtext[qid], chunks, top_k=10)
                rerank_ms = (time.perf_counter() - t1) * 1000
            return qid, _docs_from_chunks(chunks), (t1 - t0) * 1000, rerank_ms

        workers = args.rerank_workers if rerank else args.workers
        t_start = time.time()
        rows = []
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for fut in as_completed([ex.submit(one, q) for q in qids]):
                rows.append(fut.result())
        per_query = {qid: _metrics(ranked, grades[qid]) for qid, ranked, _, _ in rows}
        mean = {m: round(statistics.fmean(v[m] for v in per_query.values()), 4)
                for m in next(iter(per_query.values()))}
        retr = [r[2] for r in rows]
        rr = [r[3] for r in rows if r[3] is not None]
        latency = {
            "retrieval_p50_ms": round(_pct(retr, 50), 1),
            "retrieval_p95_ms": round(_pct(retr, 95), 1),
        }
        if rr:
            latency["rerank_p50_ms"] = round(_pct(rr, 50), 1)
            latency["rerank_p95_ms"] = round(_pct(rr, 95), 1)
        results.append({
            "variant": label, "strategy": strategy.value, "rerank": rerank,
            "candidates_fetched": fetch, "queries": len(per_query), "metrics": mean,
            "latency": latency, "concurrency": workers,
            "wall_s": round(time.time() - t_start, 1),
            "per_query": {q: {k: round(v, 4) for k, v in m.items()} for q, m in per_query.items()},
        })
        print(f"  {label:<28} nDCG@10={mean['ndcg@10']:.4f}  R@10={mean['recall@10']:.4f}  "
              f"Hit@10={mean['hit@10']:.4f}  MRR@10={mean['mrr@10']:.4f}  "
              f"p95={latency['retrieval_p95_ms']}ms"
              + (f"  rerank_p95={latency['rerank_p95_ms']}ms" if rr else ""), flush=True)

    ingest_summary = BEIR_DIR / "work" / args.dataset / "ingest_summary.json"
    out = {
        "dataset": f"BEIR/{args.dataset}", "split": "test",
        "documents_indexed": len(ready),
        "chunks_indexed": json.loads(ingest_summary.read_text())["chunks"] if ingest_summary.exists() else None,
        "queries": len(qids),
        "embedding_model": settings.embedding_model, "llm_model": settings.llm_model,
        "rrf_k": getattr(settings, "rrf_k", None), "rerank_input_k": rerank_k,
        "finished_at": time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime()),
        "machine": platform.platform(),
        "results": results,
    }
    res_dir = BEIR_DIR / "results"
    res_dir.mkdir(exist_ok=True)
    suffix = (f"-limit{args.limit}" if args.limit else "") + (f"-{args.label}" if args.label else "")
    (res_dir / f"{args.dataset}{suffix}.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    (res_dir / f"{args.dataset}{suffix}.md").write_text(_markdown(out), encoding="utf-8")
    print(f"\nWrote {res_dir / (args.dataset + suffix)}.json/.md")
    return 0


def _markdown(out: dict) -> str:
    lines = [
        f"# {out['dataset']} ({out['split']}) — retrieval benchmark",
        "",
        f"{out['documents_indexed']} documents ({out['chunks_indexed']} chunks), {out['queries']} queries "
        f"with human relevance labels. Embeddings {out['embedding_model']}, reranker {out['llm_model']}. "
        f"Finished {out['finished_at']}.",
        "",
        "| variant | nDCG@10 | Recall@5 | Recall@10 | Hit@1 | Hit@5 | Hit@10 | MRR@10 | retrieval p50 / p95 ms | rerank p95 ms |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in out["results"]:
        m, lat = r["metrics"], r["latency"]
        lines.append(
            f"| {r['variant']} | {m['ndcg@10']:.4f} | {m['recall@5']:.4f} | {m['recall@10']:.4f} | "
            f"{m['hit@1']:.4f} | {m['hit@5']:.4f} | {m['hit@10']:.4f} | {m['mrr@10']:.4f} | "
            f"{lat['retrieval_p50_ms']} / {lat['retrieval_p95_ms']} | {lat.get('rerank_p95_ms', '-')} |"
        )
    lines += ["", "Latency was measured with concurrent queries (see `concurrency` in the JSON), "
              "so it includes contention on the shared embedding endpoint."]
    return "\n".join(lines) + "\n"


def main() -> int:
    p = argparse.ArgumentParser(description="BEIR retrieval benchmark through the platform's own pipeline.")
    sub = p.add_subparsers(dest="cmd", required=True)
    pi = sub.add_parser("ingest")
    pi.add_argument("--dataset", required=True, choices=["scifact", "nfcorpus"])
    pi.add_argument("--workers", type=int, default=8)
    pi.add_argument("--limit", type=int, default=0)
    pe = sub.add_parser("eval")
    pe.add_argument("--dataset", required=True, choices=["scifact", "nfcorpus"])
    pe.add_argument("--workers", type=int, default=4)
    pe.add_argument("--rerank-workers", type=int, default=4)
    pe.add_argument("--fetch-k", type=int, default=30, help="chunks fetched before collapsing to documents")
    pe.add_argument("--limit", type=int, default=0)
    pe.add_argument("--no-rerank", action="store_true")
    pe.add_argument("--rerank-only", action="store_true",
                    help="only hybrid RRF and hybrid RRF + rerank (paired comparison)")
    pe.add_argument("--label", default="", help="suffix for the result file names")
    args = p.parse_args()
    return cmd_ingest(args) if args.cmd == "ingest" else cmd_eval(args)


if __name__ == "__main__":
    raise SystemExit(main())
