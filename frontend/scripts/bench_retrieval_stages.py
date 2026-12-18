"""Retrieval latency by stage, cold versus warm, on the platform's real store code.

Separate measurements (each strategy runs in its OWN fresh process so "cold" really is the first queries after
the process opened Chroma / SQLite, not a pass that follows another strategy's warm-up):

  embedding        the remote query-embedding call alone (unique questions, then 4 at once)
  sparse           SQLite FTS5 / BM25 only                         (RetrievalStrategy.SPARSE)
  dense            Chroma vector search only                       (RetrievalStrategy.DENSE)
  hybrid           both + RRF fusion + expansion + hydrate         (RetrievalStrategy.HYBRID_RRF)
  hybrid, scoped   hybrid with an authorised-document pre-filter   (the tenant / grant filter, NOT removed)
  hybrid, loaded   hybrid while model inference runs next to it    (--load: embed / cpu / both)

For each: cold pass (first pass in the process), `vector_store.warm()`, then warm passes. Per pass: P50 / P95 / P99,
errors, timeouts (a fallback such as vector_timeout), candidate counts, and process CPU / RSS. The query embedding
LRU is cleared before every pass, so a warm pass still pays a real remote embedding per question: the numbers are
what a user asking a NEW question sees, not a cache hit.

Production timeouts are used (retrieval 5 s, vector 8 s, embedding 10 s), the retrieval cache is off, and the run
is on a COPY of the data directory.

    python scripts/bench_retrieval_stages.py --data-dir data/ai_bench --collection coll_b41fdf7d552a \
        --out benchmarks/latency_opt/retrieval_stages.json

Nothing here changes an HNSW parameter or a filter: it only measures.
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
sys.path.insert(0, str(BACKEND / "scripts"))
sys.path.insert(0, str(BACKEND))


def pct(xs, q):
    if not xs:
        return None
    s = sorted(xs)
    return round(s[min(len(s) - 1, int(round(q * (len(s) - 1))))], 1)


def summarise(ms: list[float]) -> dict:
    return {"n": len(ms), "p50": pct(ms, .5), "p95": pct(ms, .95), "p99": pct(ms, .99),
            "mean": round(statistics.mean(ms), 1) if ms else None, "max": round(max(ms), 1) if ms else None}


class Sampler:
    """Process CPU % and RSS while a section runs."""

    def __init__(self):
        import psutil
        self.p, self.cpu, self.rss, self._stop = psutil.Process(), [], [], threading.Event()
        self.p.cpu_percent(None)
        self.t = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self._stop.wait(0.25):
            self.cpu.append(self.p.cpu_percent(None))
            self.rss.append(self.p.memory_info().rss / 1e6)

    def __enter__(self):
        self.t.start()
        return self

    def __exit__(self, *a):
        self._stop.set()
        self.t.join()

    def result(self) -> dict:
        return {"process_cpu_pct_mean": round(statistics.mean(self.cpu), 1) if self.cpu else None,
                "process_cpu_pct_max": round(max(self.cpu), 1) if self.cpu else None,
                "rss_mb_max": round(max(self.rss)) if self.rss else None}


# ----------------------------------------------------------------------------------------------- background load

class Load:
    """Model inference running NEXT TO retrieval. `embed` = remote embedding calls (a shared endpoint, as in
    production); `cpu` = a local ONNX cross-encoder scoring in a loop (CPU-bound model inference); `llm` = real
    chat calls to the LLM endpoint (only when it is reachable)."""

    def __init__(self, kinds: list[str], settings):
        self.kinds, self.settings, self.stop, self.threads, self.count = kinds, settings, threading.Event(), [], {}

    def _embed_loop(self):
        from app.core.llm_client import embed_texts
        n = 0
        while not self.stop.is_set():
            try:
                embed_texts(["retrieval benchmark background load " * 40] * 4)
                n += 1
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
        self.count["embed_calls"] = self.count.get("embed_calls", 0) + n

    def _cpu_loop(self):
        from app.services.reranking.cross_encoder import get_cross_encoder
        s = self.settings.model_copy(update={"rerank_backend": "onnx", "rerank_cross_encoder_model": "cross-encoder/ms-marco-MiniLM-L-6-v2",
                                             "rerank_local_timeout_ms": 600000})
        scorer = get_cross_encoder(s)
        pairs = [("what is mlops", "MLOps is a set of practices that combines machine learning and operations. " * 6)] * 20
        n = 0
        while not self.stop.is_set():
            try:
                scorer.score_texts(pairs[0][0], [p[1] for p in pairs])
                n += 1
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
        self.count["cpu_scorings"] = self.count.get("cpu_scorings", 0) + n

    def _llm_loop(self):
        from app.core.llm_client import chat_completion
        n = 0
        while not self.stop.is_set():
            try:
                chat_completion([{"role": "user", "content": "Write 150 words about vector databases."}], max_tokens=200, purpose="background_load")
                n += 1
            except Exception:  # noqa: BLE001
                time.sleep(1.0)
        self.count["llm_calls"] = self.count.get("llm_calls", 0) + n

    def __enter__(self):
        for kind, fn, n in (("embed", self._embed_loop, 2), ("cpu", self._cpu_loop, 2), ("llm", self._llm_loop, 2)):
            if kind in self.kinds:
                for _ in range(n):
                    t = threading.Thread(target=fn, daemon=True)
                    t.start()
                    self.threads.append(t)
        time.sleep(1.5)
        return self

    def __exit__(self, *a):
        self.stop.set()
        for t in self.threads:
            t.join(timeout=60)


# ----------------------------------------------------------------------------------------------- child process

def child(args) -> None:
    os.environ.setdefault("RETRIEVAL_TIMEOUT_MS", "5000")
    os.environ.setdefault("VECTOR_SEARCH_TIMEOUT_MS", "8000")
    os.environ.setdefault("EMBEDDING_TIMEOUT_MS", "10000")
    import retrieval_diag_lib as L
    L.redirect_storage(Path(args.data_dir))
    from app.core import llm_client
    from app.core.config import get_settings
    from app.models.schemas import RetrievalStrategy
    import run_collection_benchmark as rcb
    import run_latency_benchmark as rlb

    settings = get_settings()
    items = rcb.load_items([L.DEFAULT_ITEMS])
    questions = [it["question"] for it in items][: args.limit or None]
    t_open = time.perf_counter()
    service = rlb.build_service(settings, settings.vector_index_partitioned)
    open_ms = (time.perf_counter() - t_open) * 1000
    top_k = max(settings.top_k, settings.rerank_input_k)

    access = None
    if args.scoped:
        import json as _json
        from app.auth.authorization import AccessScope
        docs = rcb.doc_ids(Path(args.data_dir) / "metadata.db", args.collection, _json.loads(L.DEFAULT_DOC_MAP.read_text(encoding="utf-8")))
        ids = sorted(docs.values())            # doc_ids() maps benchmark name -> document id
        allowed = frozenset(ids[: max(1, len(ids) // 2)])
        access = AccessScope(tenant_id="bench", collection_id=args.collection, allowed_document_ids=allowed)

    strategy = {"sparse": RetrievalStrategy.SPARSE, "dense": RetrievalStrategy.DENSE, "hybrid": RetrievalStrategy.HYBRID_RRF}[args.mode]

    def one(q: str) -> dict:
        t = time.perf_counter()
        err = None
        try:
            r = service.retrieve_multimodal(query=q, collection_id=args.collection, top_k=top_k, strategy=strategy, access=access)
            ms = (time.perf_counter() - t) * 1000
            return {"ms": ms, "timings": r.timings, "stats": r.stats, "fallbacks": r.fallbacks, "n": len(r.chunks)}
        except Exception as exc:  # noqa: BLE001
            return {"ms": (time.perf_counter() - t) * 1000, "timings": {}, "stats": {}, "fallbacks": [], "n": 0, "error": f"{type(exc).__name__}: {exc}"}

    def run_pass(label: str, load: list[str] | None = None) -> dict:
        llm_client._embed_query_cached.cache_clear()           # a new question each time: pay the real embedding call
        rows = []
        ctx = Load(load, settings) if load else None
        sampler = Sampler()
        with sampler:
            if ctx:
                ctx.__enter__()
            try:
                t_wall = time.perf_counter()
                for q in questions:
                    rows.append(one(q))
                wall = time.perf_counter() - t_wall
            finally:
                if ctx:
                    ctx.__exit__(None, None, None)
        stage = {}
        for key in ("query_embedding", "bm25_search", "vector_search", "fusion", "expansion", "dedup_diversity", "hydrate", "document_routing"):
            vals = [r["timings"][key] for r in rows if key in r["timings"]]
            if vals:
                stage[key] = summarise(vals)
        fb = {}
        for r in rows:
            for f in r["fallbacks"]:
                fb[f] = fb.get(f, 0) + 1
        return {
            "label": label, "wall_s": round(wall, 1), "e2e_ms": summarise([r["ms"] for r in rows]),
            "first_query_ms": round(rows[0]["ms"], 1), "stages_ms": stage,
            "errors": sum(1 for r in rows if r.get("error")), "error_samples": [r["error"] for r in rows if r.get("error")][:2],
            "timeouts": sum(v for k, v in fb.items() if k.endswith("_timeout")), "fallbacks": fb,
            "candidates": {"returned_mean": round(statistics.mean(r["n"] for r in rows), 1), "returned_min": min(r["n"] for r in rows),
                           "stats_keys": sorted({k for r in rows for k in r["stats"]})[:14],
                           "pre_fusion_vector_mean": round(statistics.mean(r["stats"].get("vector_count", 0) for r in rows), 1),
                           "pre_fusion_bm25_mean": round(statistics.mean(r["stats"].get("bm25_count", 0) for r in rows), 1)},
            "resources": {**sampler.result(), "load": (ctx.count if ctx else None)},
        }

    out = {"mode": args.mode, "scoped": args.scoped, "questions": len(questions), "top_k": top_k, "open_store_ms": round(open_ms, 1), "passes": []}
    out["passes"].append(run_pass("cold (first pass in a fresh process)"))
    if args.mode != "sparse" and hasattr(service.vector_store, "warm"):
        t = time.perf_counter()
        try:
            out["warm_call"] = {**service.vector_store.warm(), "seconds": round(time.perf_counter() - t, 2)}
        except Exception as exc:  # noqa: BLE001
            out["warm_call"] = {"error": str(exc)}
    for i in range(args.warm_passes):
        out["passes"].append(run_pass(f"warm {i + 1}"))
    if args.load:
        out["passes"].append(run_pass(f"warm + concurrent load ({'+'.join(args.load)})", load=args.load))
    Path(args.child_out).write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")


def embedding_child(args) -> None:
    import retrieval_diag_lib as L
    L.redirect_storage(Path(args.data_dir))
    import run_collection_benchmark as rcb
    from app.core.llm_client import embed_text, embed_texts
    from app.core import llm_client
    items = rcb.load_items([L.DEFAULT_ITEMS])
    qs = [it["question"] for it in items]
    seq, errs = [], 0
    t_first = None
    for i, q in enumerate(qs):
        t = time.perf_counter()
        try:
            embed_text(q)
        except Exception:  # noqa: BLE001
            errs += 1
        d = (time.perf_counter() - t) * 1000
        seq.append(d)
        if i == 0:
            t_first = d
    cached = []
    for q in qs[:30]:
        t = time.perf_counter()
        embed_text(q)
        cached.append((time.perf_counter() - t) * 1000)
    llm_client._embed_query_cached.cache_clear()
    burst, lock = [], threading.Lock()

    def w(chunk):
        for q in chunk:
            t = time.perf_counter()
            try:
                embed_texts([q + " "])      # bypass the LRU
            except Exception:  # noqa: BLE001
                pass
            with lock:
                burst.append((time.perf_counter() - t) * 1000)

    ts = [threading.Thread(target=w, args=(qs[i::4][:20],)) for i in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    Path(args.child_out).write_text(json.dumps({
        "first_call_ms": round(t_first, 1), "unique_sequential": summarise(seq), "errors": errs,
        "lru_hit": summarise(cached), "four_at_once": summarise(burst)}, indent=1), encoding="utf-8")


# ----------------------------------------------------------------------------------------------- parent

def run_child(extra: list[str], tmp: Path, timeout: int = 1800) -> dict:
    tmp.unlink(missing_ok=True)
    cmd = [sys.executable, str(Path(__file__).resolve()), "--child-out", str(tmp)] + extra
    t = time.time()
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=str(BACKEND))
    if not tmp.exists():
        return {"error": f"child failed rc={proc.returncode}", "stderr_tail": proc.stderr[-1500:]}
    return json.loads(tmp.read_text(encoding="utf-8"))


def row(label, s):
    return f"| {label} | {s['n']} | {s['p50']} | {s['p95']} | {s['p99']} | {s['max']} |"


def render(report: dict) -> str:
    md = ["# Retrieval benchmark: cold vs warm, by stage", "",
          f"- run {report['started']}; host {report['host']}", f"- {report['note']}", ""]
    e = report.get("embedding")
    if e and "error" not in e:
        md += ["## Query embedding (remote BGE-M3, unique questions)", "", "| case | n | P50 ms | P95 | P99 | max |", "|---|---|---|---|---|---|",
               row("sequential, unique", e["unique_sequential"]), row("LRU hit (same question again)", e["lru_hit"]),
               row("4 at once", e["four_at_once"]), "", f"First call in a fresh process: {e['first_call_ms']} ms; errors: {e['errors']}.", ""]
    for name, d in report["runs"].items():
        if "error" in d:
            md += [f"## {name}", "", f"RUN FAILED: {d['error']}", "```", d.get("stderr_tail", ""), "```", ""]
            continue
        md += [f"## {name}", "", f"questions {d['questions']}, top_k {d['top_k']}, opening the store {d['open_store_ms']} ms"
               + (f", warm() {d['warm_call']}" if d.get("warm_call") else ""), "",
               "| pass | e2e P50 ms | P95 | P99 | max | first query | errors | timeouts | candidates (mean) | CPU % mean/max | RSS MB |",
               "|---|---|---|---|---|---|---|---|---|---|---|"]
        for p in d["passes"]:
            r = p["resources"]
            md.append(f"| {p['label']} | {p['e2e_ms']['p50']} | {p['e2e_ms']['p95']} | {p['e2e_ms']['p99']} | {p['e2e_ms']['max']} | {p['first_query_ms']} | {p['errors']} | {p['timeouts']} | "
                      f"{p['candidates']['returned_mean']} | {r['process_cpu_pct_mean']}/{r['process_cpu_pct_max']} | {r['rss_mb_max']} |")
        stages = sorted({k for p in d["passes"] for k in p["stages_ms"]})
        if stages:
            md += ["", "Stage P50 / P95 / P99 ms:", "", "| stage | " + " | ".join(p["label"].split(" (")[0] for p in d["passes"]) + " |", "|---|" + "---|" * len(d["passes"])]
            for s in stages:
                md.append(f"| {s} | " + " | ".join((lambda x: f"{x['p50']} / {x['p95']} / {x['p99']}" if x else "-")(p["stages_ms"].get(s)) for p in d["passes"]) + " |")
        loads = [p["resources"]["load"] for p in d["passes"] if p["resources"].get("load")]
        if loads:
            md += ["", f"Background work done during the loaded pass: {loads}"]
        fbs = {k: v for p in d["passes"] for k, v in p["fallbacks"].items()}
        if fbs:
            md += ["", f"Fallbacks seen: {fbs}"]
        md.append("")
    return "\n".join(md)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", required=False)
    ap.add_argument("--collection", default="coll_b41fdf7d552a")
    ap.add_argument("--out", default="benchmarks/latency_opt/retrieval_stages.json")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--warm-passes", type=int, default=2)
    ap.add_argument("--load", nargs="*", default=[], help="embed cpu llm (child: kinds to run next to retrieval in the last pass)")
    ap.add_argument("--child-out")
    ap.add_argument("--mode", choices=["sparse", "dense", "hybrid", "embedding"])
    ap.add_argument("--scoped", action="store_true")
    ap.add_argument("--only", default="", help="parent: run only the cases whose name contains this text (and skip the embedding case)")
    args = ap.parse_args()

    if args.child_out:
        (embedding_child if args.mode == "embedding" else child)(args)
        return

    tmpdir = Path(os.environ.get("TEMP", ".")) / "bench_retrieval_stages"
    tmpdir.mkdir(exist_ok=True)
    base = ["--data-dir", args.data_dir, "--collection", args.collection] + (["--limit", str(args.limit)] if args.limit else [])
    report = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "host": f"{platform.processor()}, {os.cpu_count()} logical CPUs",
              "note": "real Chroma + SQLite on a copy of the data dir, real remote embedding endpoint, retrieval cache off, production timeouts; no LLM calls unless a 'loaded' run says so",
              "runs": {}}
    if not args.only:
        report["embedding"] = run_child(base + ["--mode", "embedding"], tmpdir / "emb.json")
    runs = [("sparse (BM25 / FTS5 only)", ["--mode", "sparse"]), ("dense (Chroma only)", ["--mode", "dense"]),
            ("hybrid (RRF)", ["--mode", "hybrid"]), ("hybrid, authorised-document pre-filter (half the documents)", ["--mode", "hybrid", "--scoped"])]
    if args.load:
        runs.append((f"hybrid next to model inference ({'+'.join(args.load)})", ["--mode", "hybrid", "--load", *args.load]))
    for name, extra in runs:
        if args.only and args.only not in name:
            continue
        print(f"[{time.strftime('%H:%M:%S')}] {name}", flush=True)
        report["runs"][name] = run_child(base + extra + ["--warm-passes", str(args.warm_passes)], tmpdir / "run.json")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    out.with_suffix(".md").write_text(render(report), encoding="utf-8")
    print(render(report))


if __name__ == "__main__":
    main()
