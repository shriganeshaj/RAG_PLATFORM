"""Live end-to-end check of the diagnostics framework against the REAL app.

What is real: the platform server (uvicorn), retrieval (real BGE embeddings, real Chroma + SQLite FTS5 over a
COPY of an existing benchmark collection), the telemetry writer, the stage store, the API and the analyzer.
What is NOT real: the language model. The deployed LLM gateway returns 404 at the time of writing, so a mock
OpenAI-compatible endpoint (scripts/mock_llm_server.py) stands in for it, and its latency is whatever this
script tells it to be. Therefore:

  * every claim this script verifies is about the DIAGNOSTICS (are stages recorded, are degraded paths
    labelled, does a slowdown get flagged, does a quiet period stay quiet, are failed requests captured);
  * no number it prints is a real-provider latency, cost or quality figure.

Phases (each sends `--requests` real chat requests):

    A  baseline        mock LLM at a steady, fast latency
    B  degraded        the rerank call is made slower than the rerank deadline  -> must be flagged
    C  control         back to the baseline conditions                          -> must NOT be flagged
    D  outage          the LLM endpoint is killed                               -> failed requests must be captured

    python scripts/check_diagnostics.py --requests 36 --concurrency 4

Writes benchmarks/diagnostics/live_check.json. Exit code 0 only if every check passed.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

import run_quality_eval as rq  # noqa: E402

TOKEN = "live-diag-check-token"
CHECKS: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    CHECKS.append({"check": name, "passed": bool(ok), "detail": detail})
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""), flush=True)
    return bool(ok)


def wait_http(url: str, timeout: float = 60.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            httpx.get(url, timeout=3)
            return
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    raise RuntimeError(f"{url} did not come up")


def send(base: str, collection: str, questions: list[str], concurrency: int) -> list[int]:
    def one(q: str) -> int:
        try:
            return httpx.post(f"{base}/api/chat", json={"query": q, "collection_id": collection, "mode": "sync"}, timeout=120).status_code
        except Exception:  # noqa: BLE001
            return -1

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        return list(pool.map(one, questions))


def api(base: str, path: str, **params):
    r = httpx.get(f"{base}/api/admin/diagnostics{path}", params=params, headers={"X-Admin-Token": TOKEN}, timeout=60)
    return r.status_code, (r.json() if r.headers.get("content-type", "").startswith("application/json") else {})


def flush_wait(base: str, expect_traces: int, hours: int = 24, timeout: float = 30.0) -> dict:
    """The telemetry writer batches; wait until the expected traces are visible."""
    end = time.time() + timeout
    h: dict = {}
    while time.time() < end:
        _, h = api(base, "/health", hours=hours)
        if h.get("traces", 0) >= expect_traces:
            return h
        time.sleep(1.0)
    return h


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", type=Path, default=BACKEND / "data" / "ai_bench", help="source data dir (copied, never modified)")
    ap.add_argument("--collection", default="coll_b41fdf7d552a")
    ap.add_argument("--items", type=Path, default=BACKEND / "benchmarks" / "ai_collection" / "items.json")
    ap.add_argument("--requests", type=int, default=36)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--out", type=Path, default=BACKEND / "benchmarks" / "diagnostics" / "live_check.json")
    args = ap.parse_args()

    items = [i for i in json.loads(args.items.read_text(encoding="utf-8")) if i.get("answerable", True)]
    questions = [i["question"] for i in items]
    n = args.requests
    # A, B and C replay the SAME questions: a control phase over different questions would compare different
    # workloads (retrieval cost depends on the query), which is not a false-positive test. D only needs failures.
    phase_q = lambda k: [questions[j % len(questions)] for j in range(n)]  # noqa: E731

    work = Path(tempfile.mkdtemp(prefix="diag-live-"))
    data = work / "data"
    data.mkdir()
    print(f"copying the benchmark collection to {data} ...", flush=True)
    shutil.copy2(args.data_dir / "metadata.db", data / "metadata.db")
    shutil.copytree(args.data_dir / "chroma_db", data / "chroma_db")
    (data / "uploads").mkdir()
    (data / "assets").mkdir()

    mock_port, port = rq._free_port(), rq._free_port()
    mock_log = open(work / "mock.log", "w")
    mock = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "mock_llm_server:app", "--app-dir", str(BACKEND / "scripts"), "--host", "127.0.0.1",
         "--port", str(mock_port), "--log-level", "warning"],
        env={**os.environ, "MOCK_FLOOR_MS": "120", "MOCK_TOKENS_PER_S": "400", "MOCK_ENGINE_SLOTS": "16"},
        stdout=mock_log, stderr=subprocess.STDOUT)
    server = None
    result: dict = {"note": "LLM = mock endpoint (the real gateway returned 404). Retrieval, embeddings, storage and diagnostics are real.",
                    "requests_per_phase": n, "concurrency": args.concurrency}
    try:
        wait_http(f"http://127.0.0.1:{mock_port}/stats")
        env = rq.server_env(data, {}, {
            "LLM_URL": f"http://127.0.0.1:{mock_port}/", "ANALYTICS_ADMIN_TOKEN": TOKEN, "RERANK_TIMEOUT_MS": "2500",
            "DIAG_COLD_REQUESTS": "2", "EVALUATION_ENABLED": "true", "LLM_FALLBACK_MESSAGE_ENABLED": "false",
            "LLM_MAX_RETRIES": "0", "WORKFLOW_BACKEND": "linear",
        })
        server = rq.start_server(env, port, work / "server.log")
        base = f"http://127.0.0.1:{port}"
        rq.wait_healthy(base, server)
        mctl = lambda patch: httpx.post(f"http://127.0.0.1:{mock_port}/control", json=patch, timeout=10)  # noqa: E731
        print(f"server up at {base}; mock LLM at :{mock_port}; workdir {work}", flush=True)

        # --- warm-up (not counted: tags the first requests of the worker as 'cold') --------------------------
        send(base, args.collection, ["warm up the pipeline"], 1)

        # --- A: baseline --------------------------------------------------------------------------------------
        print("\nPhase A: baseline", flush=True)
        t_a0 = datetime.now(timezone.utc) - timedelta(seconds=5)
        codes = send(base, args.collection, phase_q(0), args.concurrency)
        check("A: all baseline requests answered", all(c == 200 for c in codes), f"{codes.count(200)}/{n} HTTP 200")
        h = flush_wait(base, n)
        t_a1 = datetime.now(timezone.utc)
        check("A: every request produced a trace record", h.get("traces", 0) >= n, f"traces={h.get('traces')}")
        _, cov = api(base, "/coverage", hours=24)
        seen = {s["stage"]: s["observed_traces"] for s in cov.get("stages", [])}
        required_seen = [s for s in cov.get("stages", []) if s["required"] and s["observed_traces"]]
        check("A: at least 12 of the 15 required stages are observed on real requests", len(required_seen) >= 12,
              f"{len(required_seen)}/15; missing={[s['stage'] for s in cov.get('stages', []) if s['required'] and not s['observed_traces']]}")
        check("A: request time is stamped on traces (trace id reaches the request row)", (h.get("request_ms") or {}).get("n", 0) >= n * 0.9,
              f"request_ms n={(h.get('request_ms') or {}).get('n')}")
        tele = sqlite3.connect(data / "telemetry.db")
        with_trace, total = tele.execute("SELECT SUM(trace_id IS NOT NULL), COUNT(*) FROM telemetry_requests WHERE endpoint LIKE '%chat%'").fetchone()
        check("A: telemetry_requests.trace_id is populated for chat requests (was NULL for every request before the fix)",
              (with_trace or 0) >= n, f"{with_trace}/{total}")
        sc, stages = api(base, "/stages", hours=24)
        st = stages.get("stages", {})
        for must in ("retrieval", "embedding", "dense_retrieval", "sparse_retrieval", "hybrid_fusion", "reranking", "generation", "query_validation"):
            check(f"A: stage '{must}' has measured percentiles", must in st and st[must]["duration_ms"]["n"] >= n * 0.8,
                  f"n={st.get(must, {}).get('duration_ms', {}).get('n')} p50={st.get(must, {}).get('duration_ms', {}).get('p50')} ms")
        _, calls = api(base, "/model-calls", hours=24)
        purposes = {g["purpose"] for g in calls.get("groups", [])}
        check("A: model calls persisted by purpose (generation and rerank)", {"generation", "rerank"} <= purposes, f"purposes={sorted(purposes)}")
        check("A: baseline rerank is healthy (no degraded rerank stage)", st.get("reranking", {}).get("degraded_rate") in (0, 0.0, None),
              f"degraded_rate={st.get('reranking', {}).get('degraded_rate')}")
        _, split = api(base, "/stages", hours=24, stage="generation")
        sp = split.get("split", {})
        check("A: cold/warm tagging separates the first requests", sp.get("cold", {}).get("n", 0) >= 1 and sp.get("warm", {}).get("n", 0) >= n * 0.8,
              f"cold={sp.get('cold', {}).get('n')} warm={sp.get('warm', {}).get('n')}")
        result["phase_a"] = {"health": {k: h.get(k) for k in ("traces", "success_rate", "degraded_rate", "failure_rate", "pipeline_ms", "request_ms")},
                             "stage_p50_p95_ms": {k: [v["duration_ms"]["p50"], v["duration_ms"]["p95"]] for k, v in st.items()}}

        # pin phase A as the baseline (the API needs a signed-in account for this; the live check uses the library call
        # against the same database the server writes to)
        from app.db import sql
        from app.diagnostics import service
        from app.diagnostics.queries import Scope

        sql.reset_for_tests("sqlite:///" + (data / "telemetry.db").as_posix())
        with sql.session_scope() as s:
            pinned = service.pin_baseline(s, Scope(tenant_id=None), t_a0, t_a1, "phase-A", created_by="live-check")
        check("A: baseline pinned from phase A", pinned["traces"] >= n, f"{pinned['traces']} traces")

        # --- B: degraded rerank ------------------------------------------------------------------------------------------------
        print("\nPhase B: rerank slower than its deadline", flush=True)
        mctl({"floor_by_purpose": {"rerank": 6000}})
        t_b0 = datetime.now(timezone.utc)
        codes = send(base, args.collection, phase_q(0), args.concurrency)
        check("B: requests still answered (degraded, not failed)", sum(1 for c in codes if c == 200) >= n * 0.95, f"{codes.count(200)}/{n}")
        flush_wait(base, 2 * n)
        hours_b = max(1, int((datetime.now(timezone.utc) - t_b0).total_seconds() // 3600) + 1)
        _, th = api(base, "/traces", hours=24, status="degraded", limit=200)
        check("B: degraded requests are listed as degraded, not success", th.get("total", 0) >= n * 0.8, f"degraded traces={th.get('total')}")
        bad = [t for t in th.get("traces", []) if "reranking" in t["degraded_stages"]]
        check("B: the degraded stage is named", len(bad) >= n * 0.8, f"{len(bad)} traces name 'reranking'")
        if bad:
            sc, d = api(base, f"/traces/{bad[0]['trace_id']}")
            rr = next((s for s in d.get("stages", []) if s["stage"] == "reranking"), {})
            check("B: drill-down shows the rerank timeout, reason and hypotheses", rr.get("status") == "degraded" and rr.get("timed_out") and "rerank" in (rr.get("fallback_reason") or "")
                  and any(h["stage"] == "reranking" for h in d.get("hypotheses", [])), f"status={rr.get('status')} reason={rr.get('fallback_reason')} deadline={rr.get('deadline_ms')}")
            rc = [c for c in d.get("model_calls", []) if c["purpose"] == "rerank"]
            check("B: the rerank model call shows its outcome", bool(rc) and rc[0]["outcome"] in ("timed_out", "cancelled", "skipped_overloaded"),
                  f"outcome={rc[0]['outcome'] if rc else None}")
        # compare the whole window so far against the pinned baseline, restricted to phase B by using a window that starts at B
        since_h = max(1, int((datetime.now(timezone.utc) - t_b0).total_seconds() / 3600) + 1)
        sc, f = api(base, "/findings", hours=since_h, baseline="pinned")
        rules = {(x["rule"], x["stage"]) for x in f.get("findings", [])}
        reg = [x for x in f.get("findings", []) if x["stage"] == "reranking" and x["kind"] == "regression"]
        check("B: a regression finding is raised for reranking against the pinned baseline", bool(reg), f"rules={sorted(r for r in rules if r[1] == 'reranking')}")
        if reg:
            x = reg[0]
            check("B: the finding carries severity, trace ids, evidence, baseline, causes, steps, confidence and the hypothesis label",
                  all(x.get(k) for k in ("severity", "trace_ids", "evidence", "baseline", "likely_causes", "investigate", "confidence")) and x["label"] == "hypothesis" and x["verified"] is False)
        result["phase_b"] = {"findings": [{k: x[k] for k in ("rule", "stage", "severity", "title", "confidence")} for x in f.get("findings", [])],
                             "insufficient": f.get("insufficient_data", [])[:5]}

        # --- C: control (back to baseline conditions) -------------------------------------------------------------------------------
        print("\nPhase C: control", flush=True)
        mctl({"floor_by_purpose": {}})
        time.sleep(1)
        t_c0 = datetime.now(timezone.utc) - timedelta(seconds=1)
        codes = send(base, args.collection, phase_q(0), args.concurrency)
        flush_wait(base, 3 * n)
        t_c1 = datetime.now(timezone.utc)
        # the control window is judged with the library over EXACTLY phase C (the API windows are hour-granular)
        with sql.session_scope() as s:
            res = service.analyze(s, Scope(tenant_id=None), t_c0, t_c1, baseline="pinned")
        regs = [f for f in res["findings"] if f["kind"] == "regression"]
        check("C: no regression is reported when conditions match the baseline (false-positive check on the real pipeline)", not regs,
              f"regressions={[(f['rule'], f['stage']) for f in regs]}")
        result["phase_c"] = {"findings": [{k: x[k] for k in ("rule", "stage", "severity", "title")} for x in res["findings"]],
                             "insufficient": res["insufficient_data"][:5]}
        # and the same window judged against phase B as the 'baseline' proves the detector would have fired the other way round
        with sql.session_scope() as s:
            res_b = service.analyze(s, Scope(tenant_id=None), t_b0, t_c0, baseline="pinned")
        regs_b = [f for f in res_b["findings"] if f["kind"] == "regression" and f["stage"] == "reranking"]
        check("B (library, exact window): the degraded phase is flagged against the baseline", bool(regs_b), f"{[(f['rule']) for f in regs_b]}")

        # --- D: outage ---------------------------------------------------------------------------------------------------------------------
        print("\nPhase D: LLM outage", flush=True)
        mock.terminate()
        mock.wait(timeout=15)
        codes = send(base, args.collection, phase_q(0)[:8], 2)
        failed_http = sum(1 for c in codes if c >= 500 or c == -1)
        flush_wait(base, 3 * n + 1)
        _, tf = api(base, "/traces", hours=24, status="failed", limit=50)
        check("D: the outage produced HTTP failures", failed_http >= 1, f"{failed_http}/{len(codes)} failed; codes={sorted(set(codes))}")
        check("D: failed requests are captured as failed traces (previously they left no record)", tf.get("total", 0) >= 1, f"failed traces={tf.get('total')}")
        if tf.get("traces"):
            t0 = tf["traces"][0]
            check("D: the failed trace names its failed stage and how it ended", bool(t0["failed_stage"]) and t0["terminal"] in ("aborted", "completed"),
                  f"failed_stage={t0['failed_stage']} terminal={t0['terminal']} reason={t0['abort_reason']}")
        _, hh = api(base, "/health", hours=24)
        check("D: failures raise the failure rate in the pipeline health overview", (hh.get("failure_rate") or 0) > 0, f"failure_rate={hh.get('failure_rate')}")
        result["phase_d"] = {"http_codes": sorted(set(codes)), "failed_traces": tf.get("total"), "top_failed_stages": hh.get("top_failed_stages")}

        # tenant isolation on the real server: an unauthenticated call is refused
        r = httpx.get(f"{base}/api/admin/diagnostics/health", timeout=10)
        check("anonymous callers are refused", r.status_code in (401, 403), f"HTTP {r.status_code}")
    finally:
        for proc in (server, mock):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    proc.kill()
        time.sleep(1)
        shutil.rmtree(work, ignore_errors=True)

    result["checks"] = CHECKS
    result["passed"] = sum(1 for c in CHECKS if c["passed"])
    result["failed"] = sum(1 for c in CHECKS if not c["passed"])
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    print(f"\n{result['passed']} passed, {result['failed']} failed -> {args.out}")
    return 0 if not result["failed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
