"""Deterministic diagnostic rules.

Pure functions of already-fetched, already-tenant-confined rows: no I/O, no clock, no randomness, no
LLM. The same input always yields the same findings, so every rule is unit-testable with fixed rows and
a false-positive test can assert that healthy data produces none.

Two families:

  * regression rules (window vs baseline) live in `regression.py`;
  * anomaly rules (abnormal inside the window, no baseline needed) live here.

Each rule states what it OBSERVED and which causes are CANDIDATES. A rule never says "root cause": a
stage that is slow while its queue is long is a correlation, so the finding is labelled a hypothesis
and names the check that would confirm or refute it.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from typing import Optional

from app.diagnostics.config import DiagSettings, get_diag_settings
from app.diagnostics.findings import Finding, hypotheses_for
from app.diagnostics.queries import stage_split, stage_statistics
from app.diagnostics.stages import STAGE_LABEL
from app.diagnostics.stats import percentile, rate


def _sample(rows: list[dict], pred, limit: int = 5, key: str = "duration_ms") -> list[str]:
    """Up to `limit` trace ids matching `pred`, worst (largest `key`) first, for drill-down."""
    picked = sorted((r for r in rows if pred(r)), key=lambda r: -(r.get(key) or 0))
    out: list[str] = []
    for r in picked:
        if r["trace_id"] not in out:
            out.append(r["trace_id"])
        if len(out) >= limit:
            break
    return out


def _detail(r: dict) -> dict:
    try:
        return json.loads(r.get("detail") or "{}")
    except (TypeError, ValueError):
        return {}


def analyze_window(
    rows: list[dict], traces: list, health: dict, model_groups: list[dict],
    cfg: Optional[DiagSettings] = None,
) -> tuple[list[Finding], list[dict]]:
    """(findings, insufficient). `rows` are stage rows, `traces` DiagTrace rows, `health` the
    `pipeline_health` roll-up, `model_groups` the ledger roll-up groups."""
    cfg = cfg or get_diag_settings()
    stats = stage_statistics(rows)
    by_stage: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_stage[r["stage"]].append(r)

    findings: list[Finding] = []
    insufficient: list[dict] = []

    # 1. Tail dominated by waiting, not working ---------------------------------------------------------
    for stage, rs in by_stage.items():
        timed = [r for r in rs if r["duration_ms"] is not None and r["queue_ms"] is not None and r["duration_ms"] > 0]
        if len(timed) < cfg.min_samples:
            if timed:
                insufficient.append({"check": "queueing_share", "stage": stage, "verdict": "insufficient_data", "n_current": len(timed),
                                     "reason": f"needs >= {cfg.min_samples} timed samples with queue data"})
            continue
        p90 = percentile([r["duration_ms"] for r in timed], 90)
        tail = [r for r in timed if r["duration_ms"] >= p90]
        shares = sorted(min(1.0, (r["queue_ms"] or 0) / r["duration_ms"]) for r in tail)
        median_share = shares[len(shares) // 2]
        if median_share >= cfg.queueing_share:
            causes, _ = hypotheses_for(stage)
            findings.append(Finding(
                rule="tail_latency_is_queueing", stage=stage, severity="medium", kind="anomaly",
                title=f"{STAGE_LABEL.get(stage, stage)}: the slowest requests spend {median_share:.0%} of their time queued, not executing",
                trace_ids=_sample(tail, lambda r: True),
                evidence={"tail_p90_ms": p90, "median_queue_share_in_tail": round(median_share, 3),
                          "tail_n": len(tail), "stage_p95_ms": stats[stage]["duration_ms"]["p95"],
                          "stage_execution_p95_ms": stats[stage]["execution_ms"]["p95"]},
                likely_causes=["Calls wait in the LLM governor / rate limiter / gateway before the provider starts.",
                               "An external dependency is saturated (shared endpoint), so admission is slow rather than compute.",
                               *[c for c in causes[:1]]],
                investigate=["Compare queue_ms and provider_ms for this stage in the model-call ledger.",
                             "Check governor in-flight caps and breaker state; check the endpoint's own queue.",
                             "Correlate with request concurrency in the stage split."],
                confidence="medium" if len(tail) >= cfg.min_rate_events * 2 else "low",
                samples={"stage_samples": len(timed), "tail": len(tail)},
            ))

    # 2. Time outside any stage (request-level) ------------------------------------------------------------
    both = [t for t in traces if t.request_ms and t.pipeline_ms]
    if len(both) >= cfg.min_samples:
        req_p95 = percentile([t.request_ms for t in both], 95)
        pipe_p95 = percentile([t.pipeline_ms for t in both], 95)
        gap_share = (req_p95 - pipe_p95) / req_p95 if req_p95 else 0
        if gap_share >= cfg.queueing_share:
            findings.append(Finding(
                rule="request_time_outside_stages", stage="response_delivery", severity="medium",
                title=f"p95 request time is {req_p95:.0f} ms but the instrumented stages account for only {pipe_p95:.0f} ms",
                trace_ids=[t.trace_id for t in sorted(both, key=lambda t: -(t.request_ms - t.pipeline_ms))[:5]],
                evidence={"request_p95_ms": req_p95, "stage_wall_p95_ms": pipe_p95, "unaccounted_share": round(gap_share, 3), "n": len(both)},
                likely_causes=["The request waited for a worker/thread before the pipeline started (saturation).",
                               "Time before the first span (authorization, body parsing) or after the last (serialisation, proxy).",
                               "A stage is not instrumented."],
                investigate=["Compare with worker count and concurrency; check the reverse proxy timings.",
                             "Look at the response_delivery stage and the telemetry-coverage panel."],
                confidence="low", samples={"traces": len(both)},
            ))
    elif both:
        insufficient.append({"check": "request_time_outside_stages", "stage": "", "verdict": "insufficient_data", "n_current": len(both),
                             "reason": f"needs >= {cfg.min_samples} traces with both request and pipeline timing"})

    # 3. Cache hits that do not make requests faster -----------------------------------------------------------
    for stage in ("retrieval", "reranking", "evaluation", "dense_retrieval"):
        rs = by_stage.get(stage, [])
        hits = [r["duration_ms"] for r in rs if r["cache"] == "hit" and r["duration_ms"] is not None]
        misses = [r["duration_ms"] for r in rs if r["cache"] == "miss" and r["duration_ms"] is not None]
        known = len(hits) + len(misses)
        if known < cfg.min_samples:
            continue
        hit_rate = len(hits) / known
        if hit_rate < cfg.cache_min_hit_rate or len(hits) < cfg.min_rate_events or len(misses) < cfg.min_rate_events:
            continue
        mh, mm = percentile(hits, 50), percentile(misses, 50)
        if mm and mh / mm > cfg.cache_no_gain_ratio:
            findings.append(Finding(
                rule="cache_hits_without_latency_gain", stage=stage, severity="low",
                title=f"{STAGE_LABEL.get(stage, stage)}: {hit_rate:.0%} cache hit rate, but hits take {mh:.0f} ms vs {mm:.0f} ms for misses",
                trace_ids=_sample(rs, lambda r: r["cache"] == "hit"),
                evidence={"hit_rate": round(hit_rate, 3), "hit_p50_ms": mh, "miss_p50_ms": mm, "ratio": round(mh / mm, 3),
                          "hits": len(hits), "misses": len(misses)},
                likely_causes=["The cache sits after the expensive work (the cost is paid before the lookup).",
                               "Hits still do the slow part (e.g. a vector search) and only skip a cheap one.",
                               "The cached value is cheap to recompute, so there is little work to avoid."],
                investigate=["Check where the cache lookup happens relative to the slow sub-stage.",
                             "Compare the sub-stage durations of hit vs miss traces in the trace drill-down.",
                             "Use the cache screen's 'avoided work' view before tuning TTL or size."],
                confidence="medium", samples={"hits": len(hits), "misses": len(misses)},
            ))

    # 4. Reranker timeouts / degradation ---------------------------------------------------------------------------
    rr = stats.get("reranking")
    if rr and rr["n"] >= cfg.min_samples:
        bad = rr["status_counts"].get("degraded", 0) + rr["status_counts"].get("failed", 0)
        bad_rate = bad / rr["n"]
        if bad >= cfg.min_rate_events and bad_rate >= cfg.rate_increase_abs:
            group = next((g for g in model_groups if g["purpose"] == "rerank"), None)
            ev = {"degraded_or_failed": bad, "n": rr["n"], "rate": round(bad_rate, 4),
                  "timeout_rate": rr["timeout_rate"], "rerank_p95_ms": rr["duration_ms"]["p95"]}
            if group:
                ev.update({"ledger_provider_p95_ms": group["provider_ms"]["p95"], "ledger_queue_p95_ms": group["queue_ms"]["p95"],
                           "ledger_timeout_rate": group["timeout_rate"], "ledger_calls": group["calls"]})
            causes, steps = hypotheses_for("reranking")
            findings.append(Finding(
                rule="reranker_degraded_or_timing_out", stage="reranking", severity="high",
                title=f"Reranking fell back to retrieval order on {bad_rate:.1%} of requests ({bad}/{rr['n']})",
                trace_ids=_sample(by_stage["reranking"], lambda r: r["status"] in ("degraded", "failed")),
                evidence=ev, likely_causes=causes, investigate=steps, confidence="medium",
                samples={"requests": rr["n"], "degraded": bad},
            ))

    # 5. Retrieval sources that failed ----------------------------------------------------------------------------------
    for stage in ("embedding", "dense_retrieval", "sparse_retrieval", "exact_retrieval"):
        st = stats.get(stage)
        if not st:
            continue
        failed = st["status_counts"].get("failed", 0)
        if st["n"] >= cfg.min_samples and failed >= cfg.min_rate_events and failed / st["n"] >= cfg.rate_increase_abs:
            causes, steps = hypotheses_for(stage)
            findings.append(Finding(
                rule="retrieval_source_failing", stage=stage, severity="high",
                title=f"{STAGE_LABEL.get(stage, stage)} did not deliver on {failed / st['n']:.1%} of requests ({failed}/{st['n']})",
                trace_ids=_sample(by_stage[stage], lambda r: r["status"] == "failed"),
                evidence={"failed": failed, "n": st["n"], "timeout_rate": st["timeout_rate"],
                          "fallback_reasons": dict(Counter(r["fallback_reason"] for r in by_stage[stage] if r["fallback_reason"]).most_common(4))},
                likely_causes=causes, investigate=steps, confidence="medium", samples={"requests": st["n"]},
            ))

    # 6. Evaluator failures -----------------------------------------------------------------------------------------------------
    ev_n = health.get("evaluated") or 0
    ev_rate = health.get("evaluator_failure_rate")
    if ev_n >= cfg.min_samples and ev_rate is not None:
        failed = round(ev_rate * ev_n)
        if failed >= cfg.min_rate_events and ev_rate >= cfg.evaluator_failure_rate:
            causes, steps = hypotheses_for("evaluation")
            findings.append(Finding(
                rule="evaluator_failures", stage="evaluation", severity="high",
                title=f"The answer evaluator failed on {ev_rate:.1%} of evaluated requests",
                trace_ids=_sample(by_stage.get("evaluation", []), lambda r: r["status"] == "failed"),
                evidence={"failed": failed, "evaluated": ev_n, "rate": ev_rate,
                          "reasons": dict(Counter(r["fallback_reason"] for r in by_stage.get("evaluation", []) if r["status"] == "failed").most_common(4))},
                likely_causes=causes + ["Because the quality gate fails closed, these answers were withheld, not served unchecked."],
                investigate=steps, confidence="medium", samples={"evaluated": ev_n},
            ))

    # 7. Context trimmed hard ---------------------------------------------------------------------------------------------------------
    cp = stats.get("compression")
    if cp and cp["n"] >= cfg.min_samples:
        deg = cp["status_counts"].get("degraded", 0)
        if deg >= cfg.min_rate_events and deg / cp["n"] >= cfg.rate_increase_abs:
            causes, steps = hypotheses_for("compression")
            findings.append(Finding(
                rule="protected_evidence_dropped_for_budget", stage="compression", severity="medium",
                title=f"The token allocator had to drop protected evidence or stayed over budget on {deg / cp['n']:.1%} of requests",
                trace_ids=_sample(by_stage["compression"], lambda r: r["status"] == "degraded"),
                evidence={"degraded": deg, "n": cp["n"]}, likely_causes=causes, investigate=steps, confidence="medium",
                samples={"requests": cp["n"]},
            ))

    # 8. Cold start and load sensitivity (informational / hypothesis) -----------------------------------------------------
    for stage in ("retrieval", "generation", "reranking"):
        sp = stage_split(rows, stage)
        cold, warm = sp["cold"], sp["warm"]
        if cold["n"] >= cfg.min_rate_events and warm["n"] >= cfg.min_samples and warm["p50"] and cold["p50"]:
            if cold["p50"] / warm["p50"] >= cfg.latency_ratio and cold["p50"] - warm["p50"] >= cfg.latency_min_delta_ms:
                findings.append(Finding(
                    rule="cold_start_penalty", stage=stage, severity="info",
                    title=f"{STAGE_LABEL.get(stage, stage)}: cold requests take {cold['p50'] / warm['p50']:.1f}x the warm median",
                    evidence={"cold_p50_ms": cold["p50"], "warm_p50_ms": warm["p50"], "cold_n": cold["n"], "warm_n": warm["n"]},
                    likely_causes=["Caches, connection pools or index pages are cold after a worker start."],
                    investigate=["Check whether warm-up is enabled and whether traffic hits freshly started workers."],
                    confidence="low", samples={"cold": cold["n"], "warm": warm["n"]},
                ))
        conc = sp["by_concurrency"]
        keys = list(conc)
        if len(keys) >= 2:
            lo, hi = conc[keys[0]], conc[keys[-1]]
            if lo["n"] >= cfg.min_samples and hi["n"] >= cfg.min_rate_events and lo["p95"] and hi["p95"] \
                    and hi["p95"] / lo["p95"] >= cfg.latency_ratio and hi["p95"] - lo["p95"] >= cfg.latency_min_delta_ms:
                findings.append(Finding(
                    rule="latency_grows_with_concurrency", stage=stage, severity="low",
                    title=f"{STAGE_LABEL.get(stage, stage)}: p95 is {hi['p95'] / lo['p95']:.1f}x higher when {keys[-1]} requests are in flight",
                    evidence={"low_bucket": keys[0], "low_p95_ms": lo["p95"], "high_bucket": keys[-1], "high_p95_ms": hi["p95"],
                              "low_n": lo["n"], "high_n": hi["n"]},
                    likely_causes=["The stage serialises on a shared resource (thread pool, lock, endpoint) that saturates under load.",
                                   "Concurrency correlates with time of day / batch jobs, so load is a proxy for another cause."],
                    investigate=["Compare queue_ms against concurrency for the model-call stages.",
                                 "Check the governor snapshot and worker count."],
                    confidence="low", samples={"low": lo["n"], "high": hi["n"]},
                ))

    # 9. Telemetry coverage -------------------------------------------------------------------------------------------------------------
    answered = [t for t in traces if t.outcome == "answered"]
    if len(answered) >= cfg.min_samples:
        have: Counter = Counter()
        for r in rows:
            have[r["stage"]] += 1
        by_trace_stages: dict[str, set] = defaultdict(set)
        for r in rows:
            by_trace_stages[r["trace_id"]].add(r["stage"])
        expected = ("query_validation", "embedding", "dense_retrieval", "generation")
        missing = {}
        for s in expected:
            n_missing = sum(1 for t in answered if s not in by_trace_stages.get(t.trace_id, set()))
            if n_missing / len(answered) >= 0.2:
                missing[s] = n_missing
        if missing:
            findings.append(Finding(
                rule="telemetry_gap", kind="coverage", severity="low",
                title="Stages expected on answered requests are missing from their records",
                evidence={"missing_stage_counts": missing, "answered_traces": len(answered)},
                likely_causes=["The stage ran but its span or timing was not written (instrumentation gap).",
                               "The stage legitimately did not run for this configuration (e.g. dense-only retrieval)."],
                investigate=["Open an affected trace and compare its spans with the stage list.",
                             "Treat latency conclusions for the missing stages as unmeasured."],
                confidence="medium", samples={"answered": len(answered)},
            ))
    return findings, insufficient


def detect_model_regressions(cur_groups: list[dict], baseline: dict, cfg: Optional[DiagSettings] = None) -> tuple[list[Finding], list[dict]]:
    """TTFT / decode-throughput / model-call timeout regressions against the baseline's model-call summary.
    The baseline stores only p95/p50 for these, so there is no significance test: confidence is capped
    at 'low' and the sample floor still applies."""
    cfg = cfg or get_diag_settings()
    findings: list[Finding] = []
    insufficient: list[dict] = []
    base = baseline.get("model_calls") or {}
    for g in cur_groups:
        b = base.get(g["purpose"])
        if not b:
            continue
        if g["calls"] < cfg.min_samples or int(b.get("calls", 0)) < cfg.min_samples:
            insufficient.append({"check": "model_call", "stage": g["purpose"], "verdict": "insufficient_data", "n_current": g["calls"], "n_baseline": b.get("calls", 0),
                                 "reason": f"needs >= {cfg.min_samples} calls on both sides"})
            continue
        cur_ttft, base_ttft = g["ttft_ms"]["p95"], b.get("ttft_p95")
        if cur_ttft and base_ttft and cur_ttft / base_ttft >= cfg.latency_ratio and cur_ttft - base_ttft >= cfg.latency_min_delta_ms:
            causes, steps = hypotheses_for("generation")
            findings.append(Finding(
                rule="ttft_regression", kind="regression", stage="generation" if g["purpose"].startswith("generation") else g["purpose"],
                title=f"{g['purpose']}: time to first token p95 {base_ttft:.0f} -> {cur_ttft:.0f} ms",
                severity="medium", evidence={"current_ttft_p95_ms": cur_ttft, "calls": g["calls"]},
                baseline={"ttft_p95_ms": base_ttft, "calls": b.get("calls")}, likely_causes=causes, investigate=steps,
                confidence="low", samples={"current": g["calls"], "baseline": b.get("calls")},
            ))
        cur_tps, base_tps = g["tokens_per_second"]["p50"], b.get("tps_p50")
        if cur_tps and base_tps and cur_tps / base_tps <= 1 / cfg.latency_ratio:
            causes, steps = hypotheses_for("generation")
            findings.append(Finding(
                rule="decode_throughput_regression", kind="regression", stage="generation" if g["purpose"].startswith("generation") else g["purpose"],
                title=f"{g['purpose']}: decode throughput p50 {base_tps:.1f} -> {cur_tps:.1f} tokens/s",
                severity="medium", evidence={"current_tps_p50": cur_tps, "calls": g["calls"]},
                baseline={"tps_p50": base_tps, "calls": b.get("calls")}, likely_causes=causes, investigate=steps,
                confidence="low", samples={"current": g["calls"], "baseline": b.get("calls")},
            ))
    return findings, insufficient
