"""Benchmark the model endpoint IN ISOLATION: no retrieval, no reranking, no evaluation.

Answers "is the slowness the endpoint or the application?" before anything in the
application is optimised. For every (prompt size x output size x concurrency) cell it fires
streaming requests straight at the chat endpoint and records what a client can observe:

  ttft_s          request sent -> first content chunk reaches the client
  total_s         request sent -> stream closed
  prompt_tokens   what the SERVER counted (usage), not our estimate
  completion_tokens
  decode_tps      completion tokens per second between first and last chunk arrival
  burst_*         how the chunks arrived (see "buffering" below)
  error / timeout

What cannot be observed from outside, and how this script handles it:

* Queue time. The server's own queue time is not exposed (no /metrics through the gateway). It is
  ESTIMATED as ttft(c) - ttft(c=1) for the same prompt, and a 1-token request with a tiny prompt
  (the "floor") bounds everything that is neither prefill nor decode. Both are reported as
  inferences, not measurements.
* Gateway buffering. If chunks arrive in large bursts rather than steadily, an intermediary is
  holding the SSE stream. Then "ttft" is when the first BURST arrived, not when the first token
  was generated, and the burst size/period is reported so the effect can be quantified.
* CPU vs GPU. Inferred from how decode throughput and prefill rate scale with prompt size and
  concurrency (continuous batching on an accelerator keeps per-stream speed roughly flat as
  concurrency grows; a CPU-bound or single-slot server divides it).

Every prompt is unique random text so server-side prefix caching cannot flatter the numbers;
`--prefix-cache-probe` measures prefix caching separately and on purpose.

Run from backend/ (needs LLM_URL / LLM_API_KEY from .env):
    python scripts/bench_inference_endpoint.py --out benchmarks/latency_opt/endpoint_bench.json
Do not run it alongside any other job that calls the model: it would measure that job.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import threading
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.core.tokens import count_tokens  # noqa: E402

_WORDS = (
    "system data model query vector index search token window server latency cache memory kernel "
    "network packet schema record field table column row batch stream queue worker thread process "
    "signal buffer driver module package release version config policy tenant session request "
    "response result metric trace span event alert budget limit quota region cluster node shard "
    "replica backup restore deploy rollout canary feature flag toggle pipeline stage artifact"
).split()


def make_prompt(target_tokens: int, out_tokens: int, seed: int) -> str:
    """~`target_tokens` of UNIQUE filler text followed by a task, so no prefix can be reused."""
    rng = random.Random(seed)
    parts: list[str] = []
    while True:
        sentence = " ".join(rng.choice(_WORDS) for _ in range(rng.randint(8, 16))).capitalize() + "."
        parts.append(sentence)
        if len(parts) % 8 == 0 and count_tokens(" ".join(parts)) >= target_tokens:
            break
    body = " ".join(parts)
    task = (
        f"\n\nIgnoring the notes above, write a long, detailed essay about the history of the "
        f"steam engine. Keep writing until you are stopped; aim for about {out_tokens} tokens."
    )
    return body + task


class Probe:
    def __init__(self, settings, timeout: float):
        self.url = settings.llm_url.rstrip("/") + "/"
        self.model = settings.llm_model
        self.headers = {"Authorization": f"Bearer {settings.llm_api_key}", "Content-Type": "application/json"}
        self.verify = getattr(settings, "llm_tls_verify", getattr(settings, "llm_verify_ssl", True))
        self.timeout = timeout

    def request(self, prompt: str, out_tokens: int, exact: bool = True) -> dict:
        body = {
            "model": self.model, "messages": [{"role": "user", "content": prompt}],
            "max_tokens": out_tokens, "temperature": 0.0, "stream": True,
            "stream_options": {"include_usage": True},
        }
        if exact and out_tokens > 1:
            body["min_tokens"] = out_tokens          # vLLM extension: force the output length
        res: dict = {"out_target": out_tokens, "error": None, "timeout": False}
        t0 = time.perf_counter()
        arrivals: list[float] = []
        usage = None
        try:
            with httpx.Client(timeout=httpx.Timeout(self.timeout, connect=15.0), verify=self.verify) as client:
                with client.stream("POST", self.url, headers=self.headers, json=body) as resp:
                    res["headers_s"] = round(time.perf_counter() - t0, 3)
                    res["status"] = resp.status_code
                    if resp.status_code >= 400:
                        res["error"] = f"HTTP {resp.status_code}: {resp.read()[:200].decode('utf-8', 'replace')}"
                    else:
                        for line in resp.iter_lines():
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data == "[DONE]":
                                break
                            try:
                                obj = json.loads(data)
                            except json.JSONDecodeError:
                                continue
                            if obj.get("usage"):
                                usage = obj["usage"]
                            choices = obj.get("choices") or []
                            if choices and (choices[0].get("delta") or {}).get("content"):
                                arrivals.append(time.perf_counter() - t0)
        except httpx.TimeoutException:
            res["timeout"], res["error"] = True, "timeout"
        except Exception as exc:  # noqa: BLE001 - a benchmark records failures, it does not stop on them
            res["error"] = f"{type(exc).__name__}: {exc}"
        total = time.perf_counter() - t0
        res["total_s"] = round(total, 3)
        res["chunks"] = len(arrivals)
        if arrivals:
            res["ttft_s"] = round(arrivals[0], 3)
            res["last_chunk_s"] = round(arrivals[-1], 3)
        if usage:
            res["prompt_tokens"] = usage.get("prompt_tokens")
            res["completion_tokens"] = usage.get("completion_tokens")
        completion = res.get("completion_tokens") or len(arrivals)
        if len(arrivals) > 1 and arrivals[-1] > arrivals[0]:
            # tokens generated after the first chunk / time between first and last chunk
            res["decode_tps"] = round((completion - 1) / (arrivals[-1] - arrivals[0]), 2)
        res.update(burst_stats(arrivals))
        return res


def burst_stats(arrivals: list[float]) -> dict:
    """Group chunks that arrived together (gap < 150 ms). A steady stream gives ~1 chunk per
    group; a buffering proxy gives a few large groups spaced seconds apart."""
    if len(arrivals) < 3:
        return {}
    groups: list[list[float]] = [[arrivals[0]]]
    for t in arrivals[1:]:
        if t - groups[-1][-1] < 0.15:
            groups[-1].append(t)
        else:
            groups.append([t])
    sizes = [len(g) for g in groups]
    starts = [g[0] for g in groups]
    periods = [b - a for a, b in zip(starts, starts[1:])]
    return {
        "burst_groups": len(groups),
        "burst_max_chunks": max(sizes),
        "burst_median_chunks": statistics.median(sizes),
        "burst_median_period_s": round(statistics.median(periods), 2) if periods else None,
    }


def pct(values: list[float], q: float):
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, int(round(q * (len(s) - 1))))], 3)


def summarize(results: list[dict]) -> dict:
    ok = [r for r in results if not r.get("error")]
    out = {"n": len(results), "errors": sum(1 for r in results if r.get("error") and not r.get("timeout")),
           "timeouts": sum(1 for r in results if r.get("timeout"))}
    for key in ("ttft_s", "total_s", "decode_tps", "prompt_tokens", "completion_tokens"):
        vals = [r[key] for r in ok if r.get(key) is not None]
        if vals:
            out[key] = {"mean": round(statistics.mean(vals), 3), "min": round(min(vals), 3),
                        "max": round(max(vals), 3), "p50": pct(vals, 0.5)}
    return out


def run_concurrent(probe: Probe, prompts: list[str], out_tokens: int) -> list[dict]:
    results: list[dict] = [{} for _ in prompts]

    def work(i: int) -> None:
        results[i] = probe.request(prompts[i], out_tokens)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(len(prompts))]
    started = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.perf_counter() - started
    for r in results:
        r["batch_wall_s"] = round(wall, 3)
    return results


def baseline_probes(probe: Probe, settings, log) -> dict:
    """What is neither prefill nor decode: network RTT, and a 1-token request with a tiny prompt."""
    out: dict = {}
    rtts = []
    for _ in range(5):
        t = time.perf_counter()
        try:
            httpx.get(settings.llm_url.rstrip("/") + "/__rtt__", headers=probe.headers, timeout=20, verify=probe.verify)
        except Exception:  # noqa: BLE001
            continue
        rtts.append((time.perf_counter() - t) * 1000)
    out["gateway_404_rtt_ms"] = [round(x) for x in rtts]
    floor = [probe.request("Say hi.", 1, exact=False) for _ in range(5)]
    out["floor_1_token_requests"] = floor
    out["floor_total_s"] = [r["total_s"] for r in floor]
    log(f"network RTT (404) ms: {out['gateway_404_rtt_ms']}")
    log(f"1-token floor total_s: {out['floor_total_s']}")
    conc = run_concurrent(probe, ["Say hi."] * 4, 1)
    out["floor_4_concurrent_total_s"] = [r["total_s"] for r in conc]
    log(f"4 concurrent 1-token total_s: {out['floor_4_concurrent_total_s']}")
    try:                                    # the embedding endpoint shares the gateway: a second RTT sample
        emb = []
        for _ in range(3):
            t = time.perf_counter()
            httpx.post(settings.embedding_url.rstrip("/") + "/embed", json={"text": "hello"}, timeout=60,
                       verify=probe.verify)
            emb.append(round((time.perf_counter() - t) * 1000))
        out["embedding_small_ms"] = emb
        log(f"embedding endpoint small request ms: {emb}")
    except Exception as exc:  # noqa: BLE001
        out["embedding_small_ms"] = f"error: {exc}"
    return out


def prefix_cache_probe(probe: Probe, log) -> dict:
    """Same 3,000-token prefix twice with a different final question; then a different prefix.
    A prefix cache shows as ttft(second) << ttft(first) while ttft(new prefix) stays high."""
    prefix = make_prompt(3000, 20, seed=424242).rsplit("\n\n", 1)[0]
    runs = []
    for i, question in enumerate(("Name one word from the notes.", "Name another word from the notes.")):
        r = probe.request(f"{prefix}\n\n{question}", 20)
        r["label"] = f"same-prefix #{i + 1}"
        runs.append(r)
    other = make_prompt(3000, 20, seed=999).rsplit("\n\n", 1)[0] + "\n\nName one word from the notes."
    r = probe.request(other, 20)
    r["label"] = "different prefix"
    runs.append(r)
    for r in runs:
        log(f"prefix probe {r['label']}: ttft={r.get('ttft_s')} total={r.get('total_s')} prompt_tokens={r.get('prompt_tokens')}")
    return {"runs": runs}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompts", type=int, nargs="+", default=[256, 1000, 3000, 5000])
    ap.add_argument("--outputs", type=int, nargs="+", default=[100, 200, 300, 500])
    ap.add_argument("--concurrency", type=int, nargs="+", default=[1, 2, 4])
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--out", default="benchmarks/latency_opt/endpoint_bench.json")
    ap.add_argument("--skip-baselines", action="store_true")
    ap.add_argument("--prefix-cache-probe", action="store_true")
    args = ap.parse_args()

    settings = get_settings()
    probe = Probe(settings, args.timeout)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    def log(msg: str) -> None:
        print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

    report: dict = {
        "started": time.strftime("%Y-%m-%d %H:%M:%S"), "endpoint": settings.llm_url, "model": settings.llm_model,
        "args": vars(args), "cells": [],
    }

    def save() -> None:
        out_path.write_text(json.dumps(report, indent=1), encoding="utf-8")

    if not args.skip_baselines:
        report["baselines"] = baseline_probes(probe, settings, log)
        save()
    if args.prefix_cache_probe:
        report["prefix_cache"] = prefix_cache_probe(probe, log)
        save()

    seed = 1000
    for prompt_tokens in args.prompts:
        for out_tokens in args.outputs:
            for conc in args.concurrency:
                for rep in range(args.reps):
                    seed += conc
                    prompts = [make_prompt(prompt_tokens, out_tokens, seed + i) for i in range(conc)]
                    results = run_concurrent(probe, prompts, out_tokens)
                    cell = {"prompt_target": prompt_tokens, "out_target": out_tokens, "concurrency": conc,
                            "rep": rep, "requests": results, "summary": summarize(results)}
                    report["cells"].append(cell)
                    save()
                    s = cell["summary"]
                    log(
                        f"p={prompt_tokens:>5} o={out_tokens:>3} c={conc} "
                        f"ttft={s.get('ttft_s', {}).get('mean')} total={s.get('total_s', {}).get('mean')} "
                        f"tps={s.get('decode_tps', {}).get('mean')} err={s['errors']} to={s['timeouts']} "
                        f"ptok={s.get('prompt_tokens', {}).get('mean')}"
                    )
    report["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save()
    log(f"done -> {out_path}")


if __name__ == "__main__":
    main()
