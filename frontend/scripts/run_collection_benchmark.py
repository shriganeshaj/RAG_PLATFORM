"""Benchmark an EXISTING, already-ingested collection end to end (no re-ingestion).

Reuses the deterministic quality harness (run_quality_eval.py): anchor-based relevance,
string-matched correctness/abstention, real server + real LLM/embedding endpoints,
per-stage latency from the trace. Differences from run_quality_eval.py:
  * the collection is looked up in the metadata DB instead of being ingested;
  * items come from one or more item files (list of items, see benchmarks/ai_collection);
  * it runs against a COPY of the data dir (--data-dir) so the live stores are untouched.

    python scripts/run_collection_benchmark.py --collection coll_b41fdf7d552a \
        --data-dir data/ai_bench --items benchmarks/ai_collection/items.json \
        --label ai-default --profile default

Item doc names (e.g. "ragas") are mapped to filenames by --doc-map (JSON name->filename);
the default map is benchmarks/ai_collection/doc_map.json.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import httpx

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

import run_quality_eval as rq  # noqa: E402
from app.services.evaluation.quality_eval import (  # noqa: E402
    aggregate, aggregate_by_category, latency_summary, relevant_chunk_ids,
)

COLLECTION_KEY = "target"


def load_items(paths: list[Path]) -> list[dict]:
    items: list[dict] = []
    for p in paths:
        for it in json.loads(p.read_text(encoding="utf-8")):
            it = dict(it)
            it["collection"] = COLLECTION_KEY
            it["facts"] = [dict(f, id=f.get("id", f"f{i + 1}")) for i, f in enumerate(it.get("facts", []))]
            items.append(it)
    return items


def doc_ids(db: Path, collection_id: str, doc_map: dict[str, str]) -> dict[str, str]:
    c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    by_file = {r[0]: r[1] for r in c.execute(
        "SELECT filename, id FROM documents WHERE collection_id=? AND status='ready'", (collection_id,))}
    missing = [f for f in doc_map.values() if f not in by_file]
    if missing:
        raise SystemExit(f"documents not found/ready in collection: {missing}")
    return {name: by_file[fn] for name, fn in doc_map.items()}


def failures_markdown(rows: list[dict]) -> str:
    out = ["", "## Per-question outcomes", "",
           "| id | category | ok | hit@K | fact cov@K | wall s | note |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        if r.get("error"):
            out.append(f"| {r['id']} | {r.get('category')} | ERR | | | {r.get('wall_ms', 0) / 1000:.1f} | {r['error'][:80]} |")
            continue
        ok = r.get("answer_correct")
        note = ""
        if r.get("answerable"):
            if r.get("false_abstention"):
                note = "false abstention"
            elif not ok:
                note = f"answer fact recall {r.get('answer_fact_recall')}"
        elif r.get("hallucinated_answer"):
            note = "HALLUCINATED"
        out.append(f"| {r['id']} | {r.get('category')} | {'yes' if ok else 'NO'} | {r.get('cand_hit_rate', '')} | "
                   f"{r.get('cand_fact_coverage', '')} | {r.get('wall_ms', 0) / 1000:.1f} | {note} |")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--collection", required=True)
    ap.add_argument("--items", nargs="+", type=Path, required=True)
    ap.add_argument("--doc-map", type=Path, default=BACKEND / "benchmarks" / "ai_collection" / "doc_map.json")
    ap.add_argument("--data-dir", type=Path, required=True, help="COPY of the data dir the server will use")
    ap.add_argument("--label", default="run")
    ap.add_argument("--profile", choices=sorted(rq.PROFILES), default="default")
    ap.add_argument("--env", action="append", default=[], metavar="KEY=VALUE")
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--concurrency", type=int, default=1,
                    help="1 (default) gives clean per-request latency; >1 measures under load")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--timeout", type=float, default=420.0)
    ap.add_argument("--out-dir", type=Path, default=BACKEND / "benchmarks" / "ai_collection" / "results")
    args = ap.parse_args()

    doc_map = json.loads(args.doc_map.read_text(encoding="utf-8"))
    docs = doc_ids(args.data_dir / "metadata.db", args.collection, doc_map)
    items = load_items(args.items)
    view = rq.CorpusView(args.data_dir / "metadata.db", docs)
    corpus = view.corpus(args.collection)

    unmatched = [f"{it['id']}/{f['id']}" for it in items if it.get("answerable", True)
                 for f in it["facts"] if not relevant_chunk_ids([f], corpus)]
    print(f"{len(items)} items, {len(corpus)} chunks in collection; unmatched gold facts: {unmatched or 'none'}")

    extra = dict(e.split("=", 1) for e in args.env)
    proc: Optional[subprocess.Popen] = None
    if args.base_url:
        base = args.base_url.rstrip("/")
    else:
        port = rq._free_port()
        base = f"http://127.0.0.1:{port}"
        env = rq.server_env(args.data_dir, rq.PROFILES[args.profile], extra)
        proc = rq.start_server(env, port, args.data_dir / f"server_{args.label}.log")
    try:
        health = rq.wait_healthy(base, proc)
        print(f"server up at {base} (profile={args.profile})")
        # warm-up so the first measured question doesn't pay model/connection start-up
        try:
            httpx.post(f"{base}/api/chat", json={"query": "warm up", "collection_id": args.collection,
                                                 "mode": "sync"}, timeout=args.timeout)
        except Exception as exc:  # noqa: BLE001
            print(f"warm-up failed (continuing): {exc!r}")

        rows: list[dict] = []
        t0 = time.time()
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            futures = {pool.submit(rq.run_item, base, it, args.collection, view, args.k, args.timeout): it
                       for it in items}
            for n, fut in enumerate(as_completed(futures), start=1):
                row = fut.result()
                rows.append(row)
                flag = "ERR" if row.get("error") else ("ok " if row.get("answer_correct") else "BAD")
                print(f"[{n:3d}/{len(items)}] {flag} {row['id']:8s} {row.get('wall_ms', 0) / 1000:6.1f}s "
                      f"{(row.get('error') or '')[:70]}", flush=True)
        rows.sort(key=lambda r: r["id"])
        scored = [r for r in rows if not r.get("error")]
        samples = [{"wall_ms": r["wall_ms"], **{k: v for k, v in (r.get("latency_ms") or {}).items()
                                                if isinstance(v, (int, float))}} for r in scored]
        report = {
            "label": args.label, "profile": args.profile, "k": args.k, "collection": args.collection,
            "dataset": ", ".join(p.name for p in args.items),
            "n_chunks": len(corpus), "n_documents": len(docs), "concurrency": args.concurrency,
            "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ"),
            "elapsed_s": round(time.time() - t0, 1),
            "server_env": {**rq.ALWAYS, **rq.PROFILES[args.profile], **extra},
            "versions": health.get("versions"),
            "n_errors": len(rows) - len(scored), "unmatched_gold_facts": unmatched,
            "overall": aggregate(scored), "by_category": aggregate_by_category(scored),
            "latency": latency_summary(samples), "rows": rows,
        }
        args.out_dir.mkdir(parents=True, exist_ok=True)
        (args.out_dir / f"{args.label}.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        md = args.out_dir / f"{args.label}.md"
        rq.write_markdown(report, md)
        md.write_text(md.read_text(encoding="utf-8") + "\n" + failures_markdown(rows) + "\n", encoding="utf-8")
        print(f"\nwrote {md}")
        for key, label in rq.HEADLINE:
            print(f"  {label:44s} {rq._fmt(report['overall'].get(key))}")
        return 0
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
