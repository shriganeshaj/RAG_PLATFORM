"""
CLI: where generation time goes on the deployed model endpoint.

Replays REAL generation prompts (the `generation` span of traces from a
`run_quality_eval.py` data dir) against the configured chat endpoint, streaming,
and measures per call: time to first token (TTFT), total time, prompt and
completion tokens, and decode speed (completion tokens / (total - TTFT)).

This separates prefill + queueing (TTFT) from decode (tokens/s), which tells
whether a shorter prompt or a shorter answer is the lever that matters.

Usage (from backend/):
    python scripts/run_generation_benchmark.py --data-dir data/quality_eval/latency --n 20
    python scripts/run_generation_benchmark.py --data-dir ... --n 20 --max-tokens 400
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import statistics
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))


def _pct(values, p):
    s = sorted(values)
    return s[min(len(s) - 1, max(0, math.ceil(p / 100 * len(s)) - 1))] if s else 0.0


def _messages(prompt: str) -> list[dict]:
    """Trace prompts are stored flattened as '[SYSTEM]\\n...\\n\\n[USER]\\n...'."""
    system, _, user = prompt.partition("\n\n[USER]\n")
    return [{"role": "system", "content": system.removeprefix("[SYSTEM]\n")},
            {"role": "user", "content": user}]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--max-tokens", type=int, default=800, help="800 = the 'auto' answer style default")
    ap.add_argument("--label", default="")
    ap.add_argument("--out", type=Path, default=BACKEND / "benchmarks" / "latency" / "generation_benchmark.json")
    args = ap.parse_args()

    from app.core.config import get_settings
    from app.core.llm_client import stream_chat_completion
    from app.core.tokens import count_message_tokens, count_tokens

    con = sqlite3.connect(f"file:{(args.data_dir / 'metadata.db').as_posix()}?mode=ro", uri=True)
    prompts = []
    for (spans_json,) in con.execute("SELECT spans_json FROM traces ORDER BY rowid"):
        gen = (json.loads(spans_json).get("generation") or {}).get("data") or {}
        if gen.get("prompt") and "[USER]" in gen["prompt"]:
            prompts.append(gen["prompt"])
    prompts = prompts[: args.n]
    print(f"{len(prompts)} real generation prompts", flush=True)

    rows = []
    for i, prompt in enumerate(prompts):
        msgs = _messages(prompt)
        t0 = time.perf_counter()
        ttft = None
        parts = []
        for delta in stream_chat_completion(messages=msgs, temperature=0.2, max_tokens=args.max_tokens):
            if ttft is None:
                ttft = time.perf_counter() - t0
            parts.append(delta)
        total = time.perf_counter() - t0
        out = "".join(parts)
        ctoks = count_tokens(out)
        decode = max(total - (ttft or total), 1e-6)
        rows.append({"prompt_tokens": count_message_tokens(msgs), "completion_tokens": ctoks,
                     "ttft_ms": round((ttft or total) * 1000, 1), "total_ms": round(total * 1000, 1),
                     "decode_tokens_per_s": round(ctoks / decode, 1)})
        print(f"  [{i + 1:2d}] prompt={rows[-1]['prompt_tokens']:5d} tok  out={ctoks:4d} tok  "
              f"ttft={rows[-1]['ttft_ms']:7.0f} ms  total={rows[-1]['total_ms']:7.0f} ms  "
              f"{rows[-1]['decode_tokens_per_s']:5.1f} tok/s", flush=True)

    def stat(k):
        v = [r[k] for r in rows]
        return {"p50": _pct(v, 50), "p95": _pct(v, 95), "mean": round(statistics.fmean(v), 1)}

    summary = {
        "label": args.label or f"max_tokens={args.max_tokens}", "model": get_settings().llm_model,
        "calls": len(rows), "max_tokens": args.max_tokens,
        "prompt_tokens": stat("prompt_tokens"), "completion_tokens": stat("completion_tokens"),
        "ttft_ms": stat("ttft_ms"), "total_ms": stat("total_ms"),
        "decode_tokens_per_s": stat("decode_tokens_per_s"),
        "share_of_time_in_decode": round(
            sum(r["total_ms"] - r["ttft_ms"] for r in rows) / max(sum(r["total_ms"] for r in rows), 1e-6), 3),
        "finished_at": time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime()), "rows": rows,
    }
    prior = json.loads(args.out.read_text(encoding="utf-8")) if args.out.exists() else {"runs": []}
    prior["runs"] = [r for r in prior["runs"] if r["label"] != summary["label"]] + [summary]
    args.out.write_text(json.dumps(prior, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
