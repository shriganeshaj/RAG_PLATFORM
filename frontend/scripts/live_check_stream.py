"""Live check of ONE streamed question, end to end, against an isolated copy of the data.

Reproduces the "what is mlops" request from the field report (collection + document scope, the
exact call the web UI makes) and prints what the new instrumentation sees:

  * client-side: time to first token, time to `done`, time until the stream closed
  * server-side: stage timings, the token-allocator report (what was reserved / kept / dropped, answer
    budget requested vs granted), the verification status, the follow-up wait
  * every model call of the request by purpose (tokens, queue vs provider ms, TTFT, tokens/s)

    python scripts/live_check_stream.py --data-dir data/ai_bench_final \
        --collection coll_b41fdf7d552a --document doc_dda9b17f9521 --query "what is mlops"

It starts its own server (never the one you are using) on a free port and stops it afterwards.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND / "scripts"))
from run_quality_eval import PROFILES, _free_port, server_env, start_server, wait_healthy  # noqa: E402


def stream_once(base: str, body: dict, timeout: float) -> dict:
    t0 = time.perf_counter()
    marks: dict = {}
    done: dict = {}
    trace_id = None
    answer: list[str] = []
    with httpx.stream("POST", f"{base}/api/chat/stream", json=body, timeout=timeout) as resp:
        resp.raise_for_status()
        event = None
        for line in resp.iter_lines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data = json.loads(line[5:])
                now = (time.perf_counter() - t0) * 1000
                if event == "meta":
                    trace_id = data.get("trace_id")
                elif event == "delta":
                    marks.setdefault("ttft_ms", now)
                    answer.append(data.get("text", ""))
                elif event == "done":
                    marks["done_ms"] = now
                    done = data
                elif event == "followups":
                    marks["followups_ms"] = now
    marks["close_ms"] = (time.perf_counter() - t0) * 1000
    return {"trace_id": trace_id, "marks": marks, "done": done, "answer": "".join(answer)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--collection", required=True)
    ap.add_argument("--document", default=None)
    ap.add_argument("--query", default="what is mlops")
    ap.add_argument("--answer-style", default="auto")
    ap.add_argument("--env", action="append", default=[], metavar="KEY=VALUE")
    ap.add_argument("--repeat", type=int, default=2, help="first run is cold (warm-up not yet finished)")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    # Follow-ups ON (the deployed default; the benchmark harness turns them off) so their cost is visible.
    extra = {"FOLLOWUP_SUGGESTIONS_ENABLED": "true"}
    extra.update(dict(e.split("=", 1) for e in args.env))
    env = server_env(args.data_dir, PROFILES["default"], extra)
    proc = start_server(env, port, args.data_dir / "server_live_check.log")
    results = []
    try:
        wait_healthy(base, proc)
        body = {"query": args.query, "collection_id": args.collection, "answer_style": args.answer_style}
        if args.document:
            body["document_id"] = args.document
        for i in range(args.repeat):
            r = stream_once(base, body, args.timeout)
            # evaluation runs after the stream closes: wait for the trace to be finalized
            trace = {}
            for _ in range(90):
                tr = httpx.get(f"{base}/api/traces/{r['trace_id']}", timeout=10)
                if tr.status_code == 200 and tr.json().get("metrics"):
                    trace = tr.json()
                    break
                time.sleep(2)
            spans = trace.get("spans", {})
            r["spans"] = {k: v.get("data") for k, v in spans.items() if k in ("retrieval", "rerank", "generation", "llm_calls", "evaluation")}
            r["span_timing_s"] = {k: [round(v["start_ts"] - trace["created_at"], 2), round((v["end_ts"] or v["start_ts"]) - v["start_ts"], 2)]
                                  for k, v in spans.items()} if trace else {}
            results.append(r)
            print(f"\n=== run {i + 1} ({'cold' if i == 0 else 'warm'}) trace={r['trace_id']}")
            m = r["marks"]
            print(f"client: ttft {m.get('ttft_ms', 0):.0f} ms | done {m.get('done_ms', 0):.0f} ms | followups {m.get('followups_ms', 0):.0f} ms | closed {m['close_ms']:.0f} ms")
            gen = (r["spans"].get("generation") or {})
            budget = gen.get("token_budget") or {}
            if budget:
                print("token budget:", json.dumps({k: budget.get(k) for k in ("window", "usable", "prompt_tokens", "blocks_in", "blocks_kept", "answer", "levers")}, default=str))
                print("  dropped:", [(d["key"], d["reason"]) for d in budget.get("dropped", [])])
            print("answer budget note:", r["done"].get("answer_budget"))
            print("verification:", (r["done"].get("answer_record") or {}).get("verification"))
            retr = r["spans"].get("retrieval") or {}
            print("retrieval fallbacks:", retr.get("fallbacks"), "| vector_count:", (retr.get("counts") or {}).get("vector_count"),
                  "| timings_ms:", {k: round(v) for k, v in (retr.get("timings_ms") or {}).items()})
            print("span (start s, duration s):", r["span_timing_s"])
            calls = (r["spans"].get("llm_calls") or {})
            for purpose, s in (calls.get("purposes") or {}).items():
                print(f"  llm[{purpose:14s}] calls={s['calls']} prompt={s['prompt_tokens']} completion={s['completion_tokens']} "
                      f"queue={s['queue_ms']:.0f}ms provider={s['provider_ms']:.0f}ms p50={s['total_ms_p50']} "
                      f"ttft_p50={s['ttft_ms_p50']} tok/s={s['tokens_per_second_p50']} cap_hits={s['hit_token_cap']}")
            print("answer tail:", repr(r["answer"][-120:]))
        health = httpx.get(f"{base}/api/health", timeout=10).json()
        print("\nhealth.llm_calls:", json.dumps({k: v for k, v in (health.get("llm_calls") or {}).items() if k != "purposes"}))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except Exception:  # noqa: BLE001
            proc.kill()
    if args.out:
        args.out.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
