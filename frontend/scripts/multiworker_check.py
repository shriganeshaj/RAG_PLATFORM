"""Multi-worker behaviour of the real application, against a mock model endpoint that observes it.

    python scripts/multiworker_check.py --data-dir <COPY of a data dir> [--workers 3] [--only s1,s3] --out report.json

Each scenario starts its own stack (N uvicorn workers + mock endpoint + a private Redis key prefix + a private
application database), runs, tears down, and records PASS/FAIL with the numbers behind it. Nothing here is
a capacity claim: the model endpoint is a mock, so these prove the application's CONTROL behaviour
(limits, cancellation, isolation, consistency, recovery), not its throughput on real hardware.

  s1  shared limit      3 workers, provider cap 4: the mock must never see more than 4 at once (control run with
                        the global limit off shows what it would have seen)
  s2  background cap    judges never exceed the background cap across workers
  s3  client disconnect closing the stream makes the provider-side request end
  s4  hung rerank       a request that never answers ends at its deadline, is hung up on, nothing stays running
  s5  redis outage      chats keep working; the degradation is counted
  s6  worker killed     one worker dies under load; the rest keep serving; its slots free up
  s7  duplicate work    every answer's judge calls == the provider's judge arrivals (nothing lost, nothing doubled)
  s8  config consistency  a threshold change is seen by every worker (with and without Redis)
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import threading
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mw_harness as h  # noqa: E402

QUESTIONS = [
    "what is mlops", "how is data validated before training", "what is model drift", "explain feature stores",
    "how do you monitor a deployed model", "what is continuous training", "why version datasets",
    "what are the stages of the ml lifecycle", "how is a model packaged for deployment", "what is a shadow deployment",
    "how are metrics tracked across experiments", "what is the role of a model registry",
    "how do you detect data skew", "what is canary release", "how is reproducibility ensured",
    "what is a rag pipeline", "what is faithfulness in evaluation", "how does hybrid retrieval work",
    "what is reciprocal rank fusion", "why rerank retrieved passages", "what is context precision",
    "how are citations validated", "what is chunking", "how does bm25 differ from dense search",
]
COMMON = {"LLM_PROVIDER_MAX_CONCURRENCY": "4", "LLM_INTERACTIVE_RESERVE": "1", "LLM_PURPOSE_QUEUE_MAX": "200",
          "LLM_GLOBAL_WAIT_S": "120", "RERANK_TIMEOUT_MS": "60000", "LLM_LEASE_TTL_S": "6"}


def result(name, ok, **evidence):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {json.dumps(evidence, default=str)[:700]}", flush=True)
    return {"scenario": name, "passed": bool(ok), "evidence": evidence}


def chats(st, n, concurrency, **kw):
    return h.run_concurrent(n, concurrency, lambda i: h.stream_chat(st.base, QUESTIONS[i % len(QUESTIONS)], st.collection, **kw))


def s1_shared_limit(data, workers):
    out = {}
    for label, extra in (("global_on", {}), ("global_off_control", {"LLM_GLOBAL_LIMITS": "off"})):
        mock = h.Mock(MOCK_FLOOR_MS=600, MOCK_ENGINE_SLOTS=64)
        st = h.Stack(data, workers, mock=mock, env={**COMMON, **extra})
        try:
            rs = chats(st, 18, 18)
            s = mock.stats()
            out[label] = {"ok": sum(1 for r in rs if r["ok"]), "of": len(rs), "mock_max_active": s["max_active"],
                          "max_active_by_purpose": s["max_active_by_purpose"], "arrivals": s["arrivals"]}
        finally:
            st.stop()
            mock.stop()
    on, off = out["global_on"], out["global_off_control"]
    ok = on["mock_max_active"] <= 4 and on["ok"] == on["of"] and off["mock_max_active"] > 4
    return result("s1 provider budget is shared across workers", ok, **out)


def s2_background_cap(data, workers):
    mock = h.Mock(MOCK_FLOOR_MS=500, MOCK_ENGINE_SLOTS=64)
    st = h.Stack(data, workers, mock=mock, env=COMMON)
    try:
        rs = chats(st, 18, 18)
        time.sleep(4)                                   # let the background judges drain
        s = mock.stats()
        judge_max = s["max_active_by_purpose"].get("judge", 0)
        cap = 4 - 1
        return result("s2 background work stays under its cross-worker cap", judge_max <= cap and all(r["ok"] for r in rs),
                      judge_max_active=judge_max, background_cap=cap, chats_ok=sum(1 for r in rs if r["ok"]),
                      ttft_p50=h.pct([r.get("ttft_ms") for r in rs], .5), ttft_p95=h.pct([r.get("ttft_ms") for r in rs], .95))
    finally:
        st.stop(); mock.stop()


def s3_client_disconnect(data, workers):
    mock = h.Mock(MOCK_FLOOR_MS=200, MOCK_ENGINE_SLOTS=16, MOCK_FLOOR_BY_PURPOSE="generation=6000")
    st = h.Stack(data, min(workers, 2), mock=mock, env=COMMON)
    try:
        r = h.stream_chat(st.base, "what is mlops", st.collection, abort_on_stage="generation", abort_delay_s=1.0, timeout=90)
        time.sleep(10)                                  # generation would have taken 6 s; wait past it
        s = mock.stats()
        gen_arr, gen_disc, gen_done = (s["arrivals"].get("generation", 0), s["client_disconnects"].get("generation", 0),
                                       s["completed"].get("generation", 0))
        ok = r.get("aborted_at_ms") is not None and gen_arr >= 1 and gen_disc >= 1 and gen_done == 0 and s["active"] == 0
        return result("s3 a client disconnect ends the provider-side generation", ok, aborted_at_ms=r.get("aborted_at_ms"),
                      generation_arrivals=gen_arr, generation_hangups_seen_by_provider=gen_disc,
                      generation_completed_anyway=gen_done, provider_active_after=s["active"])
    finally:
        st.stop(); mock.stop()


def s4_hung_rerank(data, workers):
    mock = h.Mock(MOCK_FLOOR_MS=300, MOCK_ENGINE_SLOTS=64, MOCK_HANG_PURPOSES="rerank")
    st = h.Stack(data, min(workers, 2), mock=mock, env={**COMMON, "RERANK_TIMEOUT_MS": "3000"})
    try:
        t0 = time.time()
        r = h.stream_chat(st.base, "what is mlops", st.collection, timeout=90)
        elapsed = time.time() - t0
        time.sleep(3)
        s = mock.stats()
        rr_arr, rr_disc = s["arrivals"].get("rerank", 0), s["client_disconnects"].get("rerank", 0)
        degraded = (r.get("done") or {}).get("degraded")
        ok = r["ok"] and rr_arr >= 1 and rr_disc == rr_arr and s["active"] == 0 and elapsed < 40 and bool(degraded)
        return result("s4 a hung rerank ends at its deadline and is hung up on", ok, chat_ok=r["ok"], seconds=round(elapsed, 1),
                      rerank_arrivals=rr_arr, rerank_hangups_seen_by_provider=rr_disc, provider_active_after=s["active"], degraded=degraded)
    finally:
        st.stop(); mock.stop()


def s5_redis_outage(data, workers):
    mock = h.Mock(MOCK_FLOOR_MS=300, MOCK_ENGINE_SLOTS=64)
    st = h.Stack(data, workers, mock=mock, env={**COMMON, "REDIS_URL": "redis://127.0.0.1:1/0"})
    try:
        rs = chats(st, 9, 9)
        hh = st.health()
        shared = (hh.get("llm_governor") or {}).get("shared", {})
        s = mock.stats()
        ok = all(r["ok"] for r in rs) and s["max_active"] <= 4 * workers
        return result("s5 chats survive an unreachable Redis and the degradation is counted", ok, chats_ok=sum(1 for r in rs if r["ok"]),
                      of=len(rs), degraded_acquisitions_on_one_worker=shared.get("degraded_acquisitions"),
                      mock_max_active=s["max_active"], bound_without_redis=4 * workers)
    finally:
        st.stop(); mock.stop()


def s6_worker_killed(data, workers):
    import redis as _redis

    mock = h.Mock(MOCK_FLOOR_MS=1500, MOCK_ENGINE_SLOTS=64)
    st = h.Stack(data, workers, mock=mock, env=COMMON)
    try:
        holder = {}

        def flood():
            holder["rs"] = chats(st, 15, 15, timeout=60)

        t = threading.Thread(target=flood)
        t.start()
        time.sleep(2.0)
        pids = st.worker_pids()
        import psutil

        psutil.Process(pids[0]).kill()
        t.join()
        rs = holder["rs"]
        ok_during = sum(1 for r in rs if r["ok"])
        time.sleep(10)                                   # > lease ttl (6 s): the dead worker's slots must free
        st.wait_workers(workers, 90)                     # the supervisor respawns the worker; wait until it is up
        # The flood's background judges / follow-ups legitimately hold leases while they run. Wait for the
        # provider to go idle (stable arrivals and nothing active) so what is left in Redis can only be a LEAK.
        idle_for, last = 0.0, -1
        for _ in range(240):
            snap = mock.stats()
            total = snap["total_arrivals"]
            idle_for = idle_for + 0.5 if (snap["active"] == 0 and total == last) else 0.0
            last = total
            if idle_for >= 4.0:
                break
            time.sleep(0.5)
        time.sleep(7)                                    # one more lease ttl so any orphan has expired
        r = _redis.Redis.from_url(h.REDIS_URL)
        now_ms = int(r.time()[0] * 1000 + r.time()[1] / 1000)
        # LIVE leases only: ZCARD also counts expired members until the next acquire reaps them
        leased = sum(r.zcount(k, now_ms, "+inf") for k in r.scan_iter(match=st.prefix + "llm:slots:*:total"))
        after = chats(st, 8, 4, timeout=60)
        s = mock.stats()
        ok = leased == 0 and all(x["ok"] for x in after) and s["max_active"] <= 4
        failures = [x.get("error") for x in (list(rs) + list(after)) if not x["ok"]]
        return result("s6 a killed worker neither blocks the others nor leaks slots", ok, killed_pid=pids[0], ok_during_kill=f"{ok_during}/{len(rs)}",
                      live_leases_left_in_redis=leased, after_kill_ok=f"{sum(1 for x in after if x['ok'])}/{len(after)}",
                      mock_max_active=s["max_active"], workers_alive_after=len(st.worker_pids()), failure_errors=failures[:4])
    finally:
        st.stop(); mock.stop()


def s7_duplicate_work(data, workers):
    mock = h.Mock(MOCK_FLOOR_MS=300, MOCK_ENGINE_SLOTS=64)
    st = h.Stack(data, workers, mock=mock, env=COMMON)
    try:
        rs = chats(st, 12, 6)
        time.sleep(6)
        judged = 0
        for r in rs:
            if not r.get("trace_id"):
                continue
            for _ in range(20):
                tr = httpx.get(f"{st.base}/api/traces/{r['trace_id']}", timeout=15)
                if tr.status_code == 200 and (tr.json().get("spans") or {}).get("llm_calls"):
                    judged += ((tr.json()["spans"]["llm_calls"]["data"].get("purposes") or {}).get("judge") or {}).get("calls", 0)
                    break
                time.sleep(1)
        s = mock.stats()
        arrivals = s["arrivals"].get("judge", 0)
        return result("s7 no duplicated or lost background evaluation", judged == arrivals and judged > 0, chats=len(rs),
                      judge_calls_in_traces=judged, judge_arrivals_at_provider=arrivals,
                      followups_arrivals=s["arrivals"].get("followups", 0))
    finally:
        st.stop(); mock.stop()


def _promote(appdb: Path, email: str, role: str, tenant: str = "default"):
    con = sqlite3.connect(str(appdb))
    con.execute("UPDATE users SET role=?, is_admin=1, tenant_id=? WHERE email=?", (role, tenant, email))
    con.commit(); con.close()


def _token(base, email):
    r = httpx.post(base + "/api/auth/register", json={"email": email, "password": "correct-horse-battery-1"}, headers={"X-Token-Delivery": "body"}, timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]


def s8_config_consistency(data, workers):
    outs = {}
    for label, redis_on in (("with_redis", True), ("without_redis", False)):
        st = h.Stack(data, workers, redis=redis_on, auth=True, env={**COMMON, "MCP_CONFIG_CACHE_TTL_S": "2"})
        try:
            seq = [0]

            def admin_headers():
                """A fresh super-admin token each time: access tokens live 15 minutes and this scenario can span
                longer in wall-clock (a laptop that sleeps mid-run expired one and produced a spurious 401)."""
                seq[0] += 1
                email = f"root-{label}-{seq[0]}@example.com"
                tok = _token(st.base, email)
                _promote(st.appdb, email, "super_admin")
                return {"Authorization": f"Bearer {tok}"}

            hd = admin_headers()

            def probe(n=24, threads=8):
                """n reads, each on a FRESH connection (so any worker may answer), in parallel. Returns
                [(started_at, label, seconds)]; the label names the configuration version that worker used."""
                def one(_):
                    t = time.time()
                    with httpx.Client(timeout=30) as c:
                        lab = c.get(st.base + "/api/mcp/thresholds/effective", headers=hd).json().get("label")
                    return (t, lab, time.time() - t)
                return h.run_concurrent(n, threads, one)

            probe(16)                                                         # touch every worker once
            results, read_secs = [], []
            for version, f in enumerate((0.55, 0.65, 0.75), start=1):
                hd = admin_headers()
                r = httpx.put(st.base + "/api/mcp/thresholds", json={"context_precision_min": 0.0, "faithfulness_min": f}, headers=hd, timeout=30)
                assert r.status_code == 200, f"[{label}] PUT to v{version}: {r.status_code} {r.text[:160]}"
                t_put = time.time()                                           # the write has RETURNED
                want = f"platform:v{version}"
                stale_until, rounds, probes = 0.0, 0, 0
                while rounds < 40:
                    batch = probe(24)
                    rounds += 1
                    probes += len(batch)
                    read_secs += [x[2] for x in batch]
                    old = [x for x in batch if x[1] != want]
                    if not old:
                        break
                    # staleness = how long after the write returned a read STARTING then still saw the old version
                    stale_until = max(stale_until, max(x[0] for x in old) - t_put)
                results.append({"to": want, "stale_seconds_after_write_returned": round(max(0.0, stale_until), 2),
                                "reads_until_all_current": probes})
            # concurrent writers: distinct versions, one active
            def put(i):
                return httpx.put(st.base + "/api/mcp/thresholds", json={"context_precision_min": 0.0, "faithfulness_min": 0.6 + i / 100}, headers=hd, timeout=60).status_code
            hd = admin_headers()
            codes = h.run_concurrent(8, 8, put)
            hr = httpx.get(st.base + "/api/mcp/thresholds/versions", headers=hd, timeout=30)
            if hr.status_code != 200:
                raise RuntimeError(f"history {hr.status_code}: {hr.text[:200]}; put codes {codes}")
            hist = hr.json()["versions"]
            outs[label] = {"read_latency_s_p50": round(h.pct(read_secs, .5) or 0, 2), "changes": results, "concurrent_put_codes": codes, "versions_after": [x["version"] for x in hist][:3],
                           "active_rows": sum(1 for x in hist if x["active"])}
        finally:
            st.stop()
    wr, wo = outs["with_redis"], outs["without_redis"]
    ok = (all(c["stale_seconds_after_write_returned"] <= 0.5 for c in wr["changes"])
          and all(c["stale_seconds_after_write_returned"] <= 3.5 for c in wo["changes"])
          and wr["active_rows"] == 1 and wo["active_rows"] == 1
          and all(c == 200 for c in wr["concurrent_put_codes"]) and all(c == 200 for c in wo["concurrent_put_codes"]))
    return result("s8 a threshold change reaches every worker; concurrent writers stay consistent", ok, **outs)


SCENARIOS = {"s1": s1_shared_limit, "s2": s2_background_cap, "s3": s3_client_disconnect, "s4": s4_hung_rerank,
             "s5": s5_redis_outage, "s6": s6_worker_killed, "s7": s7_duplicate_work, "s8": s8_config_consistency}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", required=True, type=Path)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--only", default="")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    chosen = [k for k in SCENARIOS if not a.only or k in a.only.split(",")]
    results = []
    for k in chosen:
        t0 = time.time()
        try:
            res = SCENARIOS[k](a.data_dir, a.workers)
        except Exception as exc:  # noqa: BLE001
            res = result(k, False, error=f"{type(exc).__name__}: {str(exc)[:300]}")
        res["seconds"] = round(time.time() - t0, 1)
        results.append(res)
    summary = {"workers": a.workers, "passed": sum(1 for r in results if r["passed"]), "total": len(results), "results": results}
    print(f"\n{summary['passed']}/{summary['total']} scenarios passed")
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
