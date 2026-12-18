"""Reproducible vector-search latency benchmark (Chroma partitions, the platform's real store code).

Answers one question with data: where does a vector search spend its time, and what makes it slow?
It does NOT change any HNSW parameter. Run it on a COPY of a data directory (it writes a scratch
collection for the "during ingestion" scenario and never touches the live index):

    python scripts/bench_vector_search.py --data-dir <COPY of data/...> --collection coll_xxx \
        --out benchmarks/vector/vector_bench.json

Query vectors are sampled from the partition's own stored embeddings, so the remote embedding call is
excluded on purpose (it is measured separately, below). Scenarios:

  1  unfiltered                  the partition alone (collection scoping is the index itself)
  2  tenant/authorised-set filter  document_id $in [authorised documents]
  3  single-document filter      document_id == X (what a document-scoped chat sends)
  4  combined filters            $in + node_type
  5  concurrent                  same collection, 1/4/8 threads, unfiltered and document-filtered
  6  during ingestion            searches while another thread upserts vectors into a scratch collection
  7  during CPU contention       searches while threads tokenise text (what rerank planning does)
  8  after restart (cold)        a fresh process: first queries after opening the client
  9  after warm-up               ChromaVectorStore.warm(), then the same queries

For every scenario: n, errors, timeouts (> --timeout-ms), min / p50 / p95 / p99 / max, and the number of
candidates returned. For filters: how many vectors matched (selectivity). A per-phase breakdown
(filter build / chroma query / result conversion) is recorded for scenario 3.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent


def _pct(values: list[float], q: float):
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, int(round(q * (len(s) - 1))))], 2)


def summarise(name: str, lat: list[float], errors: int, timeout_ms: float, extra: dict | None = None) -> dict:
    row = {
        "scenario": name, "n": len(lat) + errors, "ok": len(lat), "errors": errors,
        "error_rate": round(errors / max(1, len(lat) + errors), 4),
        "timeouts": sum(1 for x in lat if x > timeout_ms),
        "timeout_rate": round(sum(1 for x in lat if x > timeout_ms) / max(1, len(lat)), 4),
        "min_ms": round(min(lat), 2) if lat else None, "p50_ms": _pct(lat, 0.50),
        "p95_ms": _pct(lat, 0.95), "p99_ms": _pct(lat, 0.99), "max_ms": round(max(lat), 2) if lat else None,
        "mean_ms": round(statistics.fmean(lat), 2) if lat else None,
    }
    row.update(extra or {})
    return row


def open_store(data_dir: Path):
    os.environ["CHROMA_DB_DIR"] = str(data_dir / "chroma_db")
    os.environ["METADATA_DB_PATH"] = str(data_dir / "metadata.db")
    sys.path.insert(0, str(BACKEND))
    from app.core.config import get_settings
    from app.db.vector_store import get_vector_store

    return get_vector_store(), get_settings()


def sample_queries(vs, collection_id: str, version: str, n: int):
    """Stored embeddings (+ their document ids) from the partition; used as query vectors."""
    handle = vs._partition_for(collection_id, version, create=False)
    if handle is None:
        raise SystemExit(f"no partition for {collection_id} / {version}")
    got = handle.get(limit=max(n, 400), include=["embeddings", "metadatas"])
    vecs = [[float(x) for x in e] for e in got["embeddings"]]
    docs = [(m or {}).get("document_id") for m in got["metadatas"]]
    return handle, vecs, docs


def run_serial(fn, queries, repeat: int):
    lat, errors, cand = [], 0, []
    for i in range(repeat):
        q = queries[i % len(queries)]
        t = time.perf_counter()
        try:
            out = fn(q)
            lat.append((time.perf_counter() - t) * 1000)
            cand.append(len(out))
        except Exception:  # noqa: BLE001
            errors += 1
    return lat, errors, cand


def run_concurrent(fn, queries, threads: int, per_thread: int):
    lat, errors, lock = [], [0], threading.Lock()

    def worker(offset: int):
        local = []
        for i in range(per_thread):
            q = queries[(offset * 37 + i) % len(queries)]
            t = time.perf_counter()
            try:
                fn(q)
                local.append((time.perf_counter() - t) * 1000)
            except Exception:  # noqa: BLE001
                with lock:
                    errors[0] += 1
        with lock:
            lat.extend(local)

    t0 = time.perf_counter()
    ts = [threading.Thread(target=worker, args=(k,)) for k in range(threads)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    wall = time.perf_counter() - t0
    return lat, errors[0], wall


def cold_child(args) -> None:
    """Runs in a fresh process: time the first queries after opening the client, with no warm-up."""
    vs, settings = open_store(Path(args.data_dir))
    ev = settings.embedding_version
    t0 = time.perf_counter()
    handle, vecs, docs = sample_queries(vs, args.collection, ev, 60)
    open_ms = (time.perf_counter() - t0) * 1000
    doc = args.document or next(d for d in docs if d)
    lat_un, lat_doc = [], []
    for i in range(12):
        t = time.perf_counter(); vs.search(vecs[i], 20, args.collection, embedding_version=ev)
        lat_un.append((time.perf_counter() - t) * 1000)
        t = time.perf_counter(); vs.search(vecs[i + 20], 20, args.collection, document_id=doc, embedding_version=ev)
        lat_doc.append((time.perf_counter() - t) * 1000)
    print(json.dumps({"open_and_sample_ms": round(open_ms, 1), "unfiltered_ms": [round(x, 1) for x in lat_un],
                      "doc_filtered_ms": [round(x, 1) for x in lat_doc]}))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", required=True, help="a COPY of a data directory")
    ap.add_argument("--collection", required=True)
    ap.add_argument("--document", default=None, help="document id for the single-document scenarios")
    ap.add_argument("--repeat", type=int, default=200)
    ap.add_argument("--top-k", type=int, default=20)
    ap.add_argument("--timeout-ms", type=float, default=5000.0)
    ap.add_argument("--out", default=None)
    ap.add_argument("--cold-child", action="store_true")
    ap.add_argument("--skip-cold", action="store_true")
    args = ap.parse_args()
    if args.cold_child:
        cold_child(args)
        return 0

    data_dir = Path(args.data_dir)
    vs, settings = open_store(data_dir)
    ev = settings.embedding_version
    handle, vecs, docs = sample_queries(vs, args.collection, ev, 400)
    from collections import Counter

    doc_counts = Counter(d for d in docs if d)
    partition_size = handle.count()
    big_doc = args.document or doc_counts.most_common(1)[0][0]
    all_docs = [d for d, _ in doc_counts.most_common()]
    authorised = all_docs[: max(2, len(all_docs) // 2)]

    def matched(where) -> int:
        return len(handle.get(where=where, include=[])["ids"])

    selectivity = {
        "partition_vectors": partition_size,
        "single_doc_matched": matched({"document_id": big_doc}),
        "authorised_set_docs": len(authorised),
        "authorised_set_matched": matched({"document_id": {"$in": authorised}}),
        "text_only_matched": matched({"node_type": {"$in": ["text"]}}),
    }
    K = args.top_k

    def unfiltered(q): return vs.search(q, K, args.collection, embedding_version=ev)
    def tenant_set(q): return vs.search(q, K, args.collection, embedding_version=ev, document_ids=authorised)
    def one_doc(q): return vs.search(q, K, args.collection, document_id=big_doc, embedding_version=ev)
    def combined(q): return vs.search(q, K, args.collection, embedding_version=ev, document_ids=authorised,
                                      node_types=[__import__("app.models.schemas", fromlist=["NodeType"]).NodeType.TEXT])

    rows: list[dict] = []
    env = {
        "python": platform.python_version(), "platform": platform.platform(), "cpus": os.cpu_count(),
        "chromadb": __import__("chromadb").__version__, "hnsw": {"space": settings.hnsw_space, "M": settings.hnsw_m,
        "search_ef": settings.hnsw_search_ef}, "top_k": K, "repeat": args.repeat, "selectivity": selectivity,
        "embedding_dim": len(vecs[0]),
    }
    try:
        import psutil
        env["ram_gb"] = round(psutil.virtual_memory().total / 2**30, 1)
    except Exception:  # noqa: BLE001
        pass

    # 8 first: it needs a process that has NOT served a query yet, so it is a child process.
    if not args.skip_cold:
        for attempt in range(2):
            out = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--cold-child", "--data-dir", str(data_dir),
                 "--collection", args.collection, "--document", big_doc],
                capture_output=True, text=True, timeout=600, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            line = [l for l in out.stdout.splitlines() if l.startswith("{")]
            if line:
                c = json.loads(line[-1])
                rows.append(summarise("8a_cold_unfiltered_first12", c["unfiltered_ms"], 0, args.timeout_ms,
                                      {"note": f"fresh process #{attempt + 1}; OS file cache is warm"}))
                rows.append(summarise("8b_cold_doc_filtered_first12", c["doc_filtered_ms"], 0, args.timeout_ms,
                                      {"note": f"fresh process #{attempt + 1}; first call = {c['doc_filtered_ms'][0]} ms"}))
                rows[-2]["first_call_ms"] = c["unfiltered_ms"][0]
                rows[-1]["first_call_ms"] = c["doc_filtered_ms"][0]
                rows[-2]["open_and_sample_ms"] = c["open_and_sample_ms"]
            else:
                rows.append({"scenario": f"8_cold_attempt_{attempt + 1}", "error": out.stderr[-300:]})

    # warm the in-process store with a few queries of every shape, then measure scenario 1-4
    for fn in (unfiltered, one_doc, tenant_set, combined):
        for q in vecs[:3]:
            fn(q)
    for name, fn in (("1_unfiltered", unfiltered), ("2_tenant_set_filter", tenant_set),
                     ("3_single_document_filter", one_doc), ("4_combined_filter", combined)):
        lat, err, cand = run_serial(fn, vecs, args.repeat)
        rows.append(summarise(name, lat, err, args.timeout_ms,
                              {"candidates_mean": round(statistics.fmean(cand), 1) if cand else 0}))

    # phase breakdown for the single-document filter (what a document-scoped chat does)
    from app.db.vector_store import build_where
    phases = {"where_build_ms": [], "chroma_query_ms": [], "convert_ms": []}
    for i in range(args.repeat):
        q = vecs[i % len(vecs)]
        t = time.perf_counter(); where = build_where(None, big_doc, None, None, None); t1 = time.perf_counter()
        res = handle.query(query_embeddings=[q], n_results=K, where=where, include=["documents", "metadatas", "distances"])
        t2 = time.perf_counter()
        _ = [(a, b, c, d) for a, b, c, d in zip(res["ids"][0], res["documents"][0], res["metadatas"][0], res["distances"][0])]
        t3 = time.perf_counter()
        phases["where_build_ms"].append((t1 - t) * 1000)
        phases["chroma_query_ms"].append((t2 - t1) * 1000)
        phases["convert_ms"].append((t3 - t2) * 1000)
    rows.append({"scenario": "3b_phase_breakdown_single_document", **{k: {"p50": _pct(v, .5), "p95": _pct(v, .95), "max": round(max(v), 2)} for k, v in phases.items()}})

    # 5 concurrency
    for threads in (1, 4, 8):
        for name, fn in (("unfiltered", unfiltered), ("doc_filtered", one_doc)):
            lat, err, wall = run_concurrent(fn, vecs, threads, max(30, args.repeat // 2))
            rows.append(summarise(f"5_concurrent_{name}_x{threads}", lat, err, args.timeout_ms,
                                  {"threads": threads, "throughput_qps": round(len(lat) / wall, 1)}))

    # 6 during ingestion: a writer thread upserts random normalised vectors into a scratch collection
    import numpy as np
    scratch = vs.client.get_or_create_collection("bench_ingest_scratch", metadata={"hnsw:space": settings.hnsw_space})
    stop = threading.Event()
    written = [0]
    rng = np.random.default_rng(7)

    def ingest():
        i = 0
        while not stop.is_set():
            batch = rng.normal(size=(100, len(vecs[0]))).astype("float32")
            batch /= np.linalg.norm(batch, axis=1, keepdims=True)
            ids = [f"b{i + k}" for k in range(100)]
            with vs._lock:
                scratch.upsert(ids=ids, embeddings=batch.tolist(), metadatas=[{"x": 1}] * 100, documents=["x"] * 100)
            written[0] += 100
            i += 100

    th = threading.Thread(target=ingest, daemon=True)
    th.start()
    time.sleep(1.0)
    for name, fn in (("unfiltered", unfiltered), ("doc_filtered", one_doc)):
        lat, err, cand = run_serial(fn, vecs, args.repeat)
        rows.append(summarise(f"6_during_ingestion_{name}", lat, err, args.timeout_ms, {"vectors_written_meanwhile": written[0]}))
    stop.set(); th.join(10)
    try:
        vs.client.delete_collection("bench_ingest_scratch")
    except Exception:  # noqa: BLE001
        pass

    # 7 during CPU contention: threads tokenising (what rerank planning / token budgeting does)
    from app.core.tokens import count_tokens
    stop2 = threading.Event()
    text = ("The quarterly revenue figures show steady growth across regions. " * 400)

    def burn():
        while not stop2.is_set():
            count_tokens(text)

    burners = [threading.Thread(target=burn, daemon=True) for _ in range(max(2, (os.cpu_count() or 4) // 2))]
    [b.start() for b in burners]
    time.sleep(0.5)
    for name, fn in (("unfiltered", unfiltered), ("doc_filtered", one_doc)):
        lat, err, cand = run_serial(fn, vecs, args.repeat)
        rows.append(summarise(f"7_during_cpu_contention_{name}", lat, err, args.timeout_ms, {"burner_threads": len(burners)}))
    stop2.set()

    # 9 after warm-up (store.warm loads the biggest partitions)
    t = time.perf_counter()
    warm = vs.warm(max_partitions=8)
    rows.append({"scenario": "9_warm_up_call", "warm_ms": round((time.perf_counter() - t) * 1000, 1), "result": {k: warm[k] for k in ("warmed", "total_ms")}})
    for name, fn in (("unfiltered", unfiltered), ("doc_filtered", one_doc)):
        lat, err, cand = run_serial(fn, vecs, args.repeat)
        rows.append(summarise(f"9_after_warmup_{name}", lat, err, args.timeout_ms))

    report = {"environment": env, "rows": rows, "ran_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    text_out = json.dumps(report, indent=1, default=str)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text_out, encoding="utf-8")
    print(f"{'scenario':44s} {'n':>5s} {'err':>4s} {'min':>8s} {'p50':>8s} {'p95':>8s} {'p99':>8s} {'max':>8s}")
    for r in rows:
        if "p50_ms" in r:
            print(f"{r['scenario']:44s} {r['n']:5d} {r['errors']:4d} {r['min_ms']:8.1f} {r['p50_ms']:8.1f} {r['p95_ms']:8.1f} {r['p99_ms']:8.1f} {r['max_ms']:8.1f}")
        else:
            print(r["scenario"], {k: v for k, v in r.items() if k != "scenario"})
    print("selectivity:", selectivity)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
