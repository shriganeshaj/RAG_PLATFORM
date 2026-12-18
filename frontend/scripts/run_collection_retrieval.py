"""Retrieval-only benchmark of an existing collection: compare retrieval strategies.

For every answerable item, retrieve top-N chunks with each strategy and score them
against the gold anchors (deterministic, chunk level): hit rate, recall, precision, MRR,
nDCG, MAP and fact coverage at K, plus cold retrieval latency per strategy. No LLM is
involved except the query-embedding call, so it isolates retrieval quality.

    python scripts/run_collection_retrieval.py --collection coll_b41fdf7d552a \
        --data-dir data/ai_bench --items benchmarks/ai_collection/items.json

--data-dir must be a COPY of the data dir (storage paths are redirected to it before
the app settings load).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))


def _redirect_storage(data_dir: Path) -> None:
    os.environ.update({
        "UPLOAD_DIR": str(data_dir / "uploads"), "ASSETS_DIR": str(data_dir / "assets"),
        "CHROMA_DB_DIR": str(data_dir / "chroma_db"), "METADATA_DB_PATH": str(data_dir / "metadata.db"),
        "TRACE_LOG_PATH": str(data_dir / "traces.jsonl"),
        "TELEMETRY_DB_URL": "sqlite:///" + (data_dir / "telemetry.db").as_posix(),
        "SUMMARY_CACHE_PATH": str(data_dir / "summary_cache.db"),
        "CACHE_ENABLED": "false", "AUTH_ENABLED": "false",
    })


def pct(values: list[float], p: float) -> float:
    s = sorted(values)
    return round(s[min(len(s) - 1, max(0, int(round(p * (len(s) - 1)))))], 1) if s else 0.0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--collection", required=True)
    ap.add_argument("--items", nargs="+", type=Path, required=True)
    ap.add_argument("--doc-map", type=Path, default=BACKEND / "benchmarks" / "ai_collection" / "doc_map.json")
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--top-n", type=int, default=20, help="candidates retrieved per query (pipeline uses 20)")
    ap.add_argument("--ks", type=int, nargs="+", default=[1, 3, 5, 10])
    ap.add_argument("--strategies", nargs="+", default=["dense", "sparse", "hybrid_rrf", "hybrid_weighted"])
    ap.add_argument("--out", type=Path, default=BACKEND / "benchmarks" / "ai_collection" / "results" / "retrieval_strategies.json")
    args = ap.parse_args()

    _redirect_storage(args.data_dir.resolve())
    import run_collection_benchmark as rcb
    import run_latency_benchmark as rlb  # build_service
    import run_quality_eval as rq
    from app.core.config import get_settings
    from app.core.llm_client import _embed_query_cached
    from app.models.schemas import RetrievalStrategy
    from app.services.evaluation.quality_eval import RankedChunk, score_retrieval
    from app.services.retrieval.retrieval_cache import reset_caches

    doc_map = json.loads(args.doc_map.read_text(encoding="utf-8"))
    docs = rcb.doc_ids(args.data_dir / "metadata.db", args.collection, doc_map)
    view = rq.CorpusView(args.data_dir / "metadata.db", docs)
    corpus = view.corpus(args.collection)
    items = [i for i in rcb.load_items(args.items) if i.get("answerable", True)]
    settings = get_settings()
    service = rlb.build_service(settings, settings.vector_index_partitioned)
    print(f"{len(items)} answerable questions, {len(corpus)} chunks, top_n={args.top_n}, ks={args.ks}", flush=True)

    out: dict = {"collection": args.collection, "n_questions": len(items), "n_chunks": len(corpus),
                 "top_n": args.top_n, "strategies": {}}
    for name in args.strategies:
        strategy = RetrievalStrategy(name)
        per_k = {k: {m: [] for m in ("hit_rate", "recall", "precision", "mrr", "ndcg", "map", "fact_coverage")}
                 for k in args.ks}
        lat, errors, by_cat = [], 0, {}
        for it in items:
            _embed_query_cached.cache_clear()
            reset_caches()
            t0 = time.perf_counter()
            try:
                res = service.retrieve_multimodal(query=it["question"], collection_id=args.collection,
                                                  top_k=args.top_n, strategy=strategy)
            except Exception as exc:  # noqa: BLE001
                errors += 1
                print(f"  ! {it['id']}: {type(exc).__name__}: {exc}")
                continue
            lat.append((time.perf_counter() - t0) * 1000.0)
            ranked = [c for c in (view.chunk(ch.chunk_id) for ch in res.chunks) if c is not None]
            for k in args.ks:
                s = score_retrieval(it["facts"], ranked, corpus, k)
                for m in per_k[k]:
                    if m in s:
                        per_k[k][m].append(s[m])
                if k == 5:
                    by_cat.setdefault(it["category"], []).append(s.get("hit_rate", 0.0))
        mean = lambda xs: round(sum(xs) / len(xs), 4) if xs else None  # noqa: E731
        out["strategies"][name] = {
            "errors": errors,
            "latency_ms": {"p50": pct(lat, .5), "p90": pct(lat, .9), "p95": pct(lat, .95),
                           "max": round(max(lat), 1) if lat else 0, "mean": round(sum(lat) / len(lat), 1) if lat else 0},
            "at_k": {str(k): {m: mean(v) for m, v in per_k[k].items()} for k in args.ks},
            "hit_rate_at_5_by_category": {c: mean(v) for c, v in sorted(by_cat.items())},
        }
        print(f"{name:16s} hit@5={out['strategies'][name]['at_k']['5']['hit_rate']} "
              f"mrr@5={out['strategies'][name]['at_k']['5']['mrr']} "
              f"p50={out['strategies'][name]['latency_ms']['p50']}ms", flush=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
