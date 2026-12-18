"""Reproducible load test of the real application (N uvicorn workers) against a mock model endpoint.

    python scripts/load_test.py --data-dir <COPY of a data dir> --workers 2 --levels 1 2 5 10 20 --out report.json

WHAT THIS MEASURES: the application's own overhead and control behaviour under concurrency -- retrieval,
reranking orchestration, admission control, streaming, CPU and memory -- with the model endpoint replaced by a
mock of fixed, known speed (so queueing the platform adds is visible, and not buried in a real endpoint's
noise). WHAT IT DOES NOT MEASURE: real model throughput or real-endpoint latency. Treat requests/second here
as the platform's ceiling with an ideal model, never as production capacity; the machine running it is
also the machine running the mock and the client.

Two states per level, because they differ a lot:
  cold   a freshly started stack, warm-up switched OFF: the first requests pay index loading, tokenizer, TLS
  warm   a freshly started stack, warm-up ON and one request sent per worker beforehand
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import httpx  # noqa: E402
import mw_harness as h  # noqa: E402

QUESTIONS = [
    "what is mlops", "how is data validated before training", "what is model drift", "explain feature stores",
    "how do you monitor a deployed model", "what is continuous training", "why version datasets",
    "what are the stages of the ml lifecycle", "how is a model packaged for deployment", "what is a shadow deployment",
    "how are metrics tracked across experiments", "what is the role of a model registry", "how do you detect data skew",
    "what is canary release", "how is reproducibility ensured", "what is a rag pipeline", "what is faithfulness",
    "how does hybrid retrieval work", "what is reciprocal rank fusion", "why rerank retrieved passages",
    "what is context precision", "how are citations validated", "what is chunking", "how does bm25 differ from dense search",
]


class Sampler:
    """CPU% and RSS of the whole process tree (master + workers) while a level runs."""

    def __init__(self, pid: int) -> None:
        import psutil

        self.psutil = psutil
        self.pid = pid
        self.cpu: list[float] = []
        self.rss: list[float] = []
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _procs(self):
        try:
            root = self.psutil.Process(self.pid)
            return [root, *root.children(recursive=True)]
        except Exception:  # noqa: BLE001
            return []

    def _run(self) -> None:
        procs = {p.pid: p for p in self._procs()}
        for p in procs.values():
            try:
                p.cpu_percent(None)
            except Exception:  # noqa: BLE001
                pass
        while not self._stop.is_set():
            time.sleep(0.5)
            cpu, rss = 0.0, 0.0
            for p in self._procs():
                try:
                    if p.pid not in procs:
                        procs[p.pid] = p
                        p.cpu_percent(None)
                        continue
                    cpu += procs[p.pid].cpu_percent(None)
                    rss += p.memory_info().rss
                except Exception:  # noqa: BLE001
                    pass
            self.cpu.append(cpu)
            self.rss.append(rss / 2**20)

    def __enter__(self):
        self._t.start()
        return self

    def __exit__(self, *a):
        self._stop.set()
        self._t.join(3)

    def summary(self) -> dict:
        return {"cpu_pct_mean": round(sum(self.cpu) / len(self.cpu), 1) if self.cpu else None,
                "cpu_pct_max": round(max(self.cpu), 1) if self.cpu else None,
                "rss_mb_max": round(max(self.rss), 1) if self.rss else None,
                "cpus": __import__("os").cpu_count()}


def run_level(st: h.Stack, level: int, per_level: int) -> dict:
    n = max(per_level, level * 3)
    # Let the previous level's background work (judges, follow-ups) finish, so levels do not bleed into each other.
    for _ in range(240):
        snap = st.mock.stats()
        if snap["active"] <= 0:
            break
        time.sleep(0.5)
    st.mock.reset()
    with Sampler(st.proc.pid) as sampler:
        t0 = time.perf_counter()
        results = h.run_concurrent(n, level, lambda i: h.stream_chat(st.base, QUESTIONS[i % len(QUESTIONS)], st.collection, timeout=180))
        wall = time.perf_counter() - t0
    time.sleep(3)                                               # let background judges/follow-ups land
    ok = [r for r in results if r["ok"]]
    lat = lambda key: [r.get(key) for r in ok]                  # noqa: E731
    stage = lambda key: [((r.get("done") or {}).get("latency_ms") or {}).get(key) for r in ok]  # noqa: E731
    # model queue wait: from the ledger summary on a sample of traces
    queue_ms, sample = [], [r for r in ok if r.get("trace_id")][: min(6, len(ok))]
    for r in sample:
        for _ in range(8):
            tr = httpx.get(f"{st.base}/api/traces/{r['trace_id']}", timeout=20)
            if tr.status_code == 200 and (tr.json().get("spans") or {}).get("llm_calls"):
                queue_ms.append(((tr.json()["spans"]["llm_calls"]["data"]) or {}).get("queue_ms"))
                break
            time.sleep(1)
    ms = st.mock.stats()
    return {
        "concurrency": level, "requests": n, "ok": len(ok), "success_rate": round(len(ok) / n, 3),
        "error_rate": round(1 - len(ok) / n, 3), "errors": [r.get("error") for r in results if not r["ok"]][:3],
        "wall_s": round(wall, 1), "requests_per_s": round(len(ok) / wall, 3),
        "e2e_ms": {"p50": h.pct(lat("close_ms"), .5), "p95": h.pct(lat("close_ms"), .95), "p99": h.pct(lat("close_ms"), .99)},
        "answer_complete_ms": {"p50": h.pct(lat("done_ms"), .5), "p95": h.pct(lat("done_ms"), .95)},
        "client_ttft_ms": {"p50": h.pct(lat("ttft_ms"), .5), "p95": h.pct(lat("ttft_ms"), .95), "p99": h.pct(lat("ttft_ms"), .99)},
        "retrieval_ms": {"p50": h.pct(stage("retrieval_ms"), .5), "p95": h.pct(stage("retrieval_ms"), .95)},
        "rerank_ms": {"p50": h.pct(stage("rerank_ms"), .5), "p95": h.pct(stage("rerank_ms"), .95)},
        "generation_ms": {"p50": h.pct(stage("generation_ms"), .5), "p95": h.pct(stage("generation_ms"), .95)},
        "model_queue_ms_per_request_sample": {"p50": h.pct(queue_ms, .5), "max": max([q for q in queue_ms if q is not None], default=None), "n": len(queue_ms)},
        "provider_max_active": ms["max_active"], "provider_arrivals": ms["arrivals"],
        "provider_client_disconnects": ms["client_disconnects"], "provider_active_after": ms["active"],
        "resources": sampler.summary(),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", required=True, type=Path)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--levels", type=int, nargs="+", default=[1, 2, 5, 10, 20])
    ap.add_argument("--per-level", type=int, default=12, help="minimum requests per level (at least 3 x concurrency)")
    ap.add_argument("--states", nargs="+", default=["cold", "warm"])
    ap.add_argument("--mock-floor-ms", type=int, default=400)
    ap.add_argument("--mock-tokens-per-s", type=int, default=60)
    ap.add_argument("--mock-slots", type=int, default=8)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    report = {"workers": a.workers, "mock": {"floor_ms": a.mock_floor_ms, "tokens_per_s": a.mock_tokens_per_s, "engine_slots": a.mock_slots},
              "note": "mock model endpoint; platform-side behaviour only, not production capacity", "states": {}}
    base_env = {"LLM_PROVIDER_MAX_CONCURRENCY": "8", "LLM_INTERACTIVE_RESERVE": "2", "LLM_PURPOSE_QUEUE_MAX": "400",
                "LLM_GLOBAL_WAIT_S": "300", "RERANK_TIMEOUT_MS": "60000"}
    for state in a.states:
        mock = h.Mock(MOCK_FLOOR_MS=a.mock_floor_ms, MOCK_TOKENS_PER_S=a.mock_tokens_per_s, MOCK_ENGINE_SLOTS=a.mock_slots)
        env = dict(base_env)
        if state == "warm":
            env.update({"VECTOR_WARMUP_ENABLED": "true", "INFERENCE_WARMUP_ENABLED": "true"})
        st = h.Stack(a.data_dir, a.workers, mock=mock, env=env)
        try:
            if state == "warm":
                time.sleep(25)                                  # background warm-up threads (index load, tokenizer, probe)
                for i in range(a.workers * 3):                  # a few requests so each worker has served one
                    h.stream_chat(st.base, QUESTIONS[i], st.collection, timeout=120)
            rows = []
            for level in a.levels:
                row = run_level(st, level, a.per_level)
                rows.append(row)
                print(f"[{state}] c={level:2d} ok={row['ok']}/{row['requests']} rps={row['requests_per_s']} "
                      f"e2e p50/p95/p99={row['e2e_ms']['p50']}/{row['e2e_ms']['p95']}/{row['e2e_ms']['p99']} ms "
                      f"ttft p50={row['client_ttft_ms']['p50']} provider_max_active={row['provider_max_active']} "
                      f"cpu_max={row['resources']['cpu_pct_max']}% rss_max={row['resources']['rss_mb_max']}MB", flush=True)
            report["states"][state] = rows
        finally:
            st.stop()
            mock.stop()
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
