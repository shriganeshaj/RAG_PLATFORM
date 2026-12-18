"""
CLI: prove the MapReduce summarizer handles a very long document inside the LLM context window.

Runs SummarizationService.summarize_hierarchical on an already-indexed document with
a FRESH, isolated summary cache (so every call really goes to the model; nothing is
served from an earlier run), and records every LLM call: its level (map / reduce),
its prompt tokens, the requested output tokens and its latency. The report states
the largest prompt+output the model was ever asked to handle against the configured
context window.

Reads the real metadata store (read-only). Writes only under benchmarks/summarization/.

Usage (from backend/):
    python scripts/run_summarization_benchmark.py --document doc_ba772ef1cae8
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import threading
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
OUT_DIR = BACKEND / "benchmarks" / "summarization"


def _pct(values, p):
    s = sorted(values)
    return s[min(len(s) - 1, max(0, math.ceil(p / 100 * len(s)) - 1))] if s else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--document", required=True)
    ap.add_argument("--label", default="")
    ap.add_argument("--resume-cache", default="",
                    help="reuse an earlier run's summary cache: finished calls are not re-sent, "
                         "so only missing/failed calls go to the model (they are the ones logged)")
    args = ap.parse_args()

    label = args.label or args.document
    work = OUT_DIR / "work" / label
    work.mkdir(parents=True, exist_ok=True)
    cache_path = Path(args.resume_cache) if args.resume_cache else work / f"summary_cache_{int(time.time())}.db"
    os.environ["SUMMARY_CACHE_PATH"] = str(cache_path)
    os.environ["SUMMARY_FAILURES_PATH"] = str(work / "summary_failures.jsonl")
    os.environ["LANGFUSE_ENABLED"] = "false"
    sys.path.insert(0, str(BACKEND))

    from app.core.config import get_settings
    from app.core.tokens import count_message_tokens, count_tokens
    from app.db.metadata_store import get_metadata_store
    import app.services.summarization.summarization_service as svc_mod

    settings = get_settings()
    store = get_metadata_store()
    doc = store.get_document(args.document)
    if doc is None:
        print("unknown document", file=sys.stderr)
        return 2
    chunks = store.list_all_chunks(collection_id=doc.collection_id, document_id=doc.id)
    total_chars = sum(len(c.text or "") for c in chunks)
    total_tokens = sum(count_tokens(c.text or "") for c in chunks)
    print(f"{doc.filename}: {doc.page_count} pages, {len(chunks)} chunks, "
          f"{total_chars:,} chars, {total_tokens:,} tokens "
          f"(= {total_tokens / settings.llm_context_tokens:.0f}x the {settings.llm_context_tokens}-token window)",
          flush=True)

    calls: list[dict] = []
    lock = threading.Lock()
    real = svc_mod.chat_completion

    def recording(messages, temperature=0.2, max_tokens=800, model=None):
        prompt = count_message_tokens(messages)
        user = next((m["content"] for m in messages if m["role"] == "user"), "")
        t0 = time.perf_counter()
        error = None
        try:
            out = real(messages=messages, temperature=temperature, max_tokens=max_tokens, model=model)
            return out
        except Exception as exc:  # noqa: BLE001 — record, then let the service handle it
            error = f"{type(exc).__name__}: {exc}"[:200]
            out = ""
            raise
        finally:
            with lock:
                calls.append({
                    "level": "map" if "Section:" in str(user) else "reduce",
                    "prompt_tokens": prompt, "max_output_tokens": max_tokens,
                    "output_tokens": count_tokens(out or ""),
                    "latency_s": round(time.perf_counter() - t0, 2), "error": error,
                })
                n = len(calls)
            if n % 25 == 0:
                print(f"  {n} LLM calls so far", flush=True)

    svc_mod.chat_completion = recording
    t0 = time.time()
    summary = svc_mod.SummarizationService(settings=settings).summarize_hierarchical(chunks, job_id=f"bench_{label}")
    elapsed = time.time() - t0

    ok = [c for c in calls if not c["error"]]
    peak = max((c["prompt_tokens"] + c["max_output_tokens"] for c in calls), default=0)
    by_level = {}
    for lvl in ("map", "reduce"):
        sel = [c for c in calls if c["level"] == lvl]
        if sel:
            by_level[lvl] = {
                "calls": len(sel),
                "max_prompt_tokens": max(c["prompt_tokens"] for c in sel),
                "mean_prompt_tokens": round(statistics.fmean(c["prompt_tokens"] for c in sel)),
                "latency_p50_s": _pct([c["latency_s"] for c in sel], 50),
                "latency_p95_s": _pct([c["latency_s"] for c in sel], 95),
            }
    report = {
        "document": doc.filename, "document_id": doc.id, "pages": doc.page_count,
        "chunks": len(chunks), "input_chars": total_chars, "input_tokens": total_tokens,
        "llm_model": settings.llm_model, "context_window_tokens": settings.llm_context_tokens,
        "batch_chars": settings.summarize_batch_chars,
        "max_concurrency": settings.summarize_max_concurrency,
        "llm_calls": len(calls), "failed_calls": len(calls) - len(ok),
        "peak_prompt_plus_output_tokens": peak,
        "peak_fraction_of_window": round(peak / settings.llm_context_tokens, 3),
        "by_level": by_level,
        "elapsed_s": round(elapsed, 1),
        "summary_words": len(summary.split()),
        "compression_ratio": round(total_tokens / max(count_tokens(summary), 1), 1),
        "finished_at": time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime()),
        "calls": calls,
    }
    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / f"{label}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (OUT_DIR / f"{label}_summary.md").write_text(summary, encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "calls"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
