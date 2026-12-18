"""
CLI: user-perceived latency of the STREAMING endpoint the web UI uses.

`run_quality_eval.py` measures quality through sync /api/chat, where the LLM-judge
evaluation blocks the response. The UI calls /api/chat/stream instead, where
evaluation and the MCP decision run after the stream closes, so the latency a user
feels is different and is measured here, client-side, per question:

  ttft_ms    request sent -> first `delta` frame (first visible answer text)
  done_ms    request sent -> `done` frame (the answer is complete)
  close_ms   request sent -> stream closed (follow-up suggestions arrive before this)

plus the server's own stage timings from the `done` frame's latency_ms.

Same isolated server and corpus as run_quality_eval.py (reuses its data dir), caches
off. Follow-up suggestions are ON as in the deployed default.

    python scripts/run_stream_latency.py --label stream-baseline --concurrency 1 \\
        --env LLM_HTTP_POOLING_ENABLED=false --env SPELL_CORRECTION_CORPUS_VOCAB_ENABLED=false
    python scripts/run_stream_latency.py --label stream-after --concurrency 1
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND / "scripts"))
from run_quality_eval import DATASET_DEFAULT, EVAL_ROOT, _free_port, server_env, start_server, wait_healthy  # noqa: E402

OUT_DIR = BACKEND / "benchmarks" / "latency"


def _pct(values, p):
    s = sorted(values)
    return s[min(len(s) - 1, max(0, math.ceil(p / 100 * len(s)) - 1))] if s else None


def stream_one(base: str, item: dict, collection_id: str, timeout: float) -> dict:
    row = {"id": item["id"], "category": item["category"], "answerable": item.get("answerable", True)}
    t0 = time.perf_counter()
    event = None
    try:
        with httpx.stream("POST", f"{base}/api/chat/stream", timeout=timeout,
                          json={"query": item["question"], "collection_id": collection_id}) as r:
            if r.status_code != 200:
                row["error"] = f"HTTP {r.status_code}"
                return row
            for line in r.iter_lines():
                if line.startswith("event:"):
                    event = line[6:].strip()
                    continue
                if not line.startswith("data:"):
                    continue
                now = (time.perf_counter() - t0) * 1000
                data = json.loads(line[5:].strip() or "{}")
                if event in ("delta", "replace") and "ttft_ms" not in row:
                    row["ttft_ms"] = round(now, 1)
                elif event == "done":
                    row["done_ms"] = round(now, 1)
                    row["server"] = data.get("latency_ms") or {}
                    row["provisional"] = data.get("provisional")
                elif event == "error":
                    row["error"] = data.get("detail", "error frame")
        row["close_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    except Exception as exc:  # noqa: BLE001
        row["error"] = repr(exc)[:200]
    return row


def summarize(rows: list[dict]) -> dict:
    ok = [r for r in rows if not r.get("error") and "done_ms" in r]
    out = {}
    for key in ("ttft_ms", "done_ms", "close_ms"):
        v = [r[key] for r in ok if key in r]
        out[key] = {"n": len(v), "p50": _pct(v, 50), "p90": _pct(v, 90), "p95": _pct(v, 95), "p99": _pct(v, 99),
                    "mean": round(statistics.fmean(v), 1) if v else None}
    stage_keys = sorted({k for r in ok for k in (r.get("server") or {})})
    out["server_stages"] = {}
    for k in stage_keys:
        v = [r["server"][k] for r in ok if isinstance((r.get("server") or {}).get(k), (int, float))]
        if v:
            out["server_stages"][k] = {"n": len(v), "p50": round(_pct(v, 50), 1), "p95": round(_pct(v, 95), 1)}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--env", action="append", default=[], metavar="KEY=VALUE")
    ap.add_argument("--dataset", type=Path, default=DATASET_DEFAULT)
    ap.add_argument("--data-dir", type=Path, default=EVAL_ROOT / "latency")
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    ingest = json.loads((args.data_dir / "ingest_map.json").read_text(encoding="utf-8"))
    items = json.loads(args.dataset.read_text(encoding="utf-8"))["items"]
    if args.limit:
        items = items[: args.limit]
    extra = dict(kv.split("=", 1) for kv in args.env)
    env = server_env(args.data_dir, {"FOLLOWUP_SUGGESTIONS_ENABLED": "true"}, extra)
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    proc = start_server(env, port, args.data_dir / f"server_{args.label}.log")
    rows = []
    try:
        wait_healthy(base, proc)
        print(f"server up ({base}); {len(items)} questions, concurrency={args.concurrency}, env={extra}", flush=True)
        t_start = time.time()
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            futs = [pool.submit(stream_one, base, it, ingest["collections"][it["collection"]], args.timeout)
                    for it in items]
            for n, fut in enumerate(as_completed(futs), start=1):
                r = fut.result()
                rows.append(r)
                print(f"[{n:3d}/{len(items)}] {r['id']:12s} ttft={r.get('ttft_ms', 0) / 1000:6.2f}s "
                      f"done={r.get('done_ms', 0) / 1000:6.2f}s close={r.get('close_ms', 0) / 1000:6.2f}s "
                      f"{r.get('error') or ''}", flush=True)
        elapsed = time.time() - t_start
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except Exception:  # noqa: BLE001
            proc.kill()

    rows.sort(key=lambda r: r["id"])
    report = {
        "label": args.label, "concurrency": args.concurrency, "env": extra, "questions": len(rows),
        "errors": sum(1 for r in rows if r.get("error")), "elapsed_s": round(elapsed, 1),
        "throughput_answers_per_min": round(60 * len([r for r in rows if not r.get("error")]) / elapsed, 2),
        "finished_at": time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime()),
        "all": summarize(rows),
        "by_category": {c: summarize([r for r in rows if r["category"] == c]) for c in sorted({r["category"] for r in rows})},
        "rows": rows,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / f"{args.label}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    a = report["all"]
    print(json.dumps({k: report[k] for k in ("label", "concurrency", "questions", "errors", "elapsed_s",
                                             "throughput_answers_per_min")}))
    for k in ("ttft_ms", "done_ms", "close_ms"):
        print(f"  {k:9} {a[k]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
