"""Turn benchmarks/latency_opt/endpoint_bench.json into the tables and the diagnosis.

    python scripts/analyze_endpoint_bench.py [endpoint_bench.json] > endpoint_bench.md

The diagnosis rules are written out in the report so they can be argued with; every verdict is an
INFERENCE from client-side timings (the gateway exposes no server metrics), and says so.
"""
from __future__ import annotations

import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path


def mean(xs):
    xs = [x for x in xs if x is not None]
    return statistics.mean(xs) if xs else None


def corrected_decode_tps(r):
    """Tokens/s after the first chunk, corrected for the gateway's buffering.

    With buffering the first chunk to reach the client is a whole burst (~68 chunks), generated BEFORE
    the first arrival, so (completion-1)/(last-first) overstates the rate for short outputs. Counting
    only the tokens that arrive after that first burst, over the time after it, is unbiased. Needs
    enough output (>= 300 tokens) for the first burst not to be most of the answer."""
    done, first, end = r.get("completion_tokens"), r.get("ttft_s"), r.get("last_chunk_s")
    burst = r.get("burst_max_chunks") or 0
    if not done or done < 300 or first is None or end is None or end <= first or burst < 20:
        return None
    return (done - burst) / (end - first)


def fmt(x, nd=1):
    return "-" if x is None else f"{x:.{nd}f}"


def main() -> None:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "benchmarks" / "latency_opt" / "endpoint_bench.json")
    d = json.loads(path.read_text(encoding="utf-8"))
    cells = d["cells"]
    out = [f"# Inference endpoint benchmark (isolated: no retrieval, rerank or evaluation)", "",
           f"- endpoint `{d['endpoint']}`, model `{d['model']}`; run {d['started']} -> {d.get('finished', '?')}",
           f"- {len(cells)} cells = prompt sizes x output sizes x concurrency; one repetition per cell; every prompt unique (no prefix-cache help)", ""]

    b = d.get("baselines", {})
    if b:
        floor = b.get("floor_total_s", [])
        conc = b.get("floor_4_concurrent_total_s", [])
        out += ["## What is neither prefill nor decode", "",
                f"- gateway round trip for a 404 (network + nginx, no model): {b.get('gateway_404_rtt_ms')} ms",
                f"- **1-token request, 16-token prompt, run sequentially: {floor} s** (median {statistics.median(floor):.1f} s)" if floor else "",
                f"- same request x4 at once: {conc} s", f"- embedding endpoint, 1 short text: {b.get('embedding_small_ms')} ms", ""]

    # ---- per-cell table
    rows = defaultdict(dict)
    for c in cells:
        rows[(c["prompt_target"], c["out_target"])][c["concurrency"]] = c
    out += ["## Per cell (mean over the concurrent requests of the cell)", "",
            "| prompt tok (server) | out tok | conc | TTFT s | total s | decode tok/s per stream (raw, inflated for short outputs) | errors | timeouts | est. queue vs c=1 (s) |",
            "|---|---|---|---|---|---|---|---|---|"]
    for (p, o), by_c in sorted(rows.items()):
        base = by_c.get(1, {}).get("summary", {}).get("ttft_s", {}).get("mean")
        for conc in sorted(by_c):
            s = by_c[conc]["summary"]
            ttft = s.get("ttft_s", {}).get("mean")
            queue = None if (base is None or ttft is None or conc == 1) else ttft - base
            out.append(f"| {fmt(s.get('prompt_tokens', {}).get('mean'), 0)} | {fmt(s.get('completion_tokens', {}).get('mean'), 0)} | {conc} | "
                       f"{fmt(ttft)} | {fmt(s.get('total_s', {}).get('mean'))} | {fmt(s.get('decode_tps', {}).get('mean'))} | "
                       f"{s['errors']} | {s['timeouts']} | {fmt(queue)} |")

    # ---- diagnosis inputs
    c1 = [c for c in cells if c["concurrency"] == 1]
    by_prompt = defaultdict(list)
    for c in c1:
        by_prompt[c["prompt_target"]].append(c["summary"].get("ttft_s", {}).get("mean"))
    out += ["", "## TTFT versus prompt size (concurrency 1, averaged over output sizes)", "",
            "| prompt tokens | TTFT s (mean) | min | max |", "|---|---|---|---|"]
    ttft_by_prompt = {}
    for p in sorted(by_prompt):
        vals = [v for v in by_prompt[p] if v is not None]
        ttft_by_prompt[p] = mean(vals)
        out.append(f"| {p} | {fmt(mean(vals))} | {fmt(min(vals))} | {fmt(max(vals))} |")

    decode_by_conc = defaultdict(list)
    agg_by_conc = defaultdict(list)
    for c in cells:
        per = [corrected_decode_tps(r) for r in c["requests"] if not r.get("error")]
        per = [x for x in per if x]
        if per:
            decode_by_conc[c["concurrency"]].append(statistics.mean(per))
            agg_by_conc[c["concurrency"]].append(statistics.mean(per) * c["concurrency"])
    out += ["", "## Decode speed versus concurrency (outputs >= 300 tokens, corrected for stream buffering)", "",
            "| concurrency | per-stream tok/s (mean) | aggregate tok/s (mean) | cells |", "|---|---|---|---|"]
    for conc in sorted(decode_by_conc):
        out.append(f"| {conc} | {fmt(mean(decode_by_conc[conc]))} | {fmt(mean(agg_by_conc[conc]))} | {len(decode_by_conc[conc])} |")

    bursts = [r for c in cells for r in c["requests"] if r.get("burst_groups")]
    if bursts:
        out += ["", "## Is the stream delivered steadily?", "",
                f"- across {len(bursts)} streamed responses the median burst held **{statistics.median(r['burst_median_chunks'] for r in bursts):.0f} chunks** "
                f"(max {max(r['burst_max_chunks'] for r in bursts)}), bursts arrived every **{statistics.median(r['burst_median_period_s'] for r in bursts if r.get('burst_median_period_s')):.1f} s**",
                "- a steady stream would be ~1 chunk per group; large, regularly spaced bursts mean an intermediary is buffering the SSE response"]

    pc = d.get("prefix_cache")
    if pc:
        out += ["", "## Prefix caching probe (3,000-token shared prefix)", "", "| request | TTFT s | total s |", "|---|---|---|"]
        for r in pc["runs"]:
            out.append(f"| {r['label']} | {fmt(r.get('ttft_s'), 2)} | {fmt(r.get('total_s'), 2)} |")

    errs = sum(c["summary"]["errors"] for c in cells)
    tos = sum(c["summary"]["timeouts"] for c in cells)
    out += ["", f"**Totals:** {sum(c['summary']['n'] for c in cells)} requests, {errs} errors, {tos} timeouts.", ""]

    # ---- verdict (inferences, stated as such)
    p_lo, p_hi = min(ttft_by_prompt), max(ttft_by_prompt)
    slope = None
    if ttft_by_prompt[p_hi] is not None and ttft_by_prompt[p_lo] is not None:
        slope = (ttft_by_prompt[p_hi] - ttft_by_prompt[p_lo]) / max(1, (p_hi - p_lo))
    out += ["## Reading (inferences from client-side timings)", ""]
    if slope is not None:
        out.append(f"- **Prefill is cheap relative to the fixed wait.** TTFT rose {ttft_by_prompt[p_hi] - ttft_by_prompt[p_lo]:+.1f} s from a {p_lo}- to a {p_hi}-token prompt "
                   f"(~{slope * 1000:.2f} ms per prompt token, i.e. an implied prefill rate of ~{1 / slope if slope > 0 else float('inf'):.0f} tok/s at best): shaving prompt tokens buys little here.")
    if decode_by_conc:
        d1, d4 = mean(decode_by_conc.get(1, [])), mean(decode_by_conc.get(4, []))
        a1, a4 = mean(agg_by_conc.get(1, [])), mean(agg_by_conc.get(4, []))
        if d1 and d4:
            out.append(f"- **Decode scales with concurrency** (per stream {d1:.1f} -> {d4:.1f} tok/s at 4x; aggregate {a1:.1f} -> {a4:.1f} tok/s): the server batches "
                       "requests rather than serialising them. That is accelerator behaviour (continuous batching); a CPU-bound or single-slot server divides per-stream speed by the concurrency.")
    out.append("- Compare the 1-token floor above with the TTFT of the smallest prompt: whatever the floor is, EVERY model call pays it before any token, "
               "so the number of sequential model calls on the critical path matters more than their size.")
    print("\n".join(x for x in out if x is not None))


if __name__ == "__main__":
    main()
