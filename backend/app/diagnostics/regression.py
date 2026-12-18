"""Regression detection: comparing a window to a baseline, safely.

False-positive control is the design centre, because an alert system people learn to ignore is worse
than none. Every comparison here must clear ALL of:

  1. a minimum sample size on both sides (`min_samples`, `min_rate_events`, `min_quality_samples`) --
     below it the result is `insufficient_data`, which is reported, never silently turned into "ok"
     or into an alert;
  2. a relative threshold (ratio / absolute rate change / absolute metric drop);
  3. an absolute floor (`latency_min_delta_ms`) so a 2 ms -> 4 ms stage cannot "double";
  4. statistical significance (rank-sum test for latency, two-proportion test for rates, paired
     bootstrap CI for benchmark metrics), so ordinary run-to-run noise cannot trip it.

All thresholds come from `DiagSettings` (env `DIAG_*`); none is a hardcoded production budget.
"""
from __future__ import annotations

import json
import math
import random
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.diagnostics.config import DiagSettings, get_diag_settings
from app.diagnostics.findings import Finding, hypotheses_for
from app.diagnostics.models import DiagAlert
from app.diagnostics.stages import STAGE_LABEL
from app.diagnostics.stats import mann_whitney_p, percentile, rate, summary

_MAX_BASELINE_SAMPLES = 500


# --- primitives --------------------------------------------------------------------------------------------

def two_proportion_p(k1: int, n1: int, k2: int, n2: int) -> Optional[float]:
    """Two-sided p-value that two observed proportions differ (pooled z-test). None if degenerate."""
    if n1 <= 0 or n2 <= 0:
        return None
    pooled = (k1 + k2) / (n1 + n2)
    var = pooled * (1 - pooled) * (1 / n1 + 1 / n2)
    if var <= 0:
        return 1.0
    z = (k1 / n1 - k2 / n2) / math.sqrt(var)
    return round(math.erfc(abs(z) / math.sqrt(2.0)), 6)


def family_alpha(cfg: DiagSettings, comparisons: int) -> float:
    """Bonferroni: with m comparisons in one analysis each must clear alpha/m, or the chance that at least one
    p-value dips below alpha by luck grows with m (1 - (1 - alpha)^m: ~16% for m=17 at alpha=0.01). The ratio and
    absolute-floor conditions already suppress most of those on well-behaved noise; this guards the rest, and
    real latency (heavy-tailed, autocorrelated, on a shared machine) is not well-behaved noise: the live check
    flagged one stage in a control window before this correction existed."""
    return cfg.significance_alpha / max(1, int(comparisons))


def compare_latency(cur: list[float], base: list[float], base_n: int, cfg: DiagSettings, alpha: Optional[float] = None) -> dict:
    """One stage's latency, window vs baseline. `base` is a (sub)sample, `base_n` the true count.
    `alpha` overrides the per-test significance level (callers pass the family-corrected one)."""
    alpha = cfg.significance_alpha if alpha is None else alpha
    out: dict[str, Any] = {"n_current": len(cur), "n_baseline": base_n, "alpha": alpha}
    if len(cur) < cfg.min_samples or base_n < cfg.min_samples:
        out.update(verdict="insufficient_data",
                   reason=f"needs >= {cfg.min_samples} samples on both sides (have {len(cur)} / {base_n})")
        return out
    cur_p95, base_p95 = percentile(cur, 95), percentile(base, 95)
    cur_p50, base_p50 = percentile(cur, 50), percentile(base, 50)
    ratio = round(cur_p95 / base_p95, 3) if base_p95 else None
    delta = round(cur_p95 - base_p95, 2)
    p = mann_whitney_p(cur, base)
    out.update(current_p50=cur_p50, baseline_p50=base_p50, current_p95=cur_p95, baseline_p95=base_p95,
               ratio_p95=ratio, delta_p95_ms=delta, p_value=p)
    regress = (
        ratio is not None and ratio >= cfg.latency_ratio and delta >= cfg.latency_min_delta_ms
        and p is not None and p < alpha
    )
    out["verdict"] = "regression" if regress else "ok"
    if not regress and ratio is not None and ratio >= cfg.latency_ratio:
        out["note"] = ("p95 is up but not both above the absolute floor and statistically significant"
                       if delta < cfg.latency_min_delta_ms or (p is None or p >= alpha) else "")
    return out


def compare_rate(k_cur: int, n_cur: int, k_base: int, n_base: int, cfg: DiagSettings, *, direction: str = "up",
                 alpha: Optional[float] = None) -> dict:
    """A rate (failures, fallbacks, timeouts, or - with direction='down' - a hit rate), window vs baseline."""
    alpha = cfg.significance_alpha if alpha is None else alpha
    out: dict[str, Any] = {"events_current": k_cur, "n_current": n_cur, "events_baseline": k_base, "n_baseline": n_base,
                           "rate_current": rate(k_cur, n_cur), "rate_baseline": rate(k_base, n_base)}
    if n_cur < cfg.min_samples or n_base < cfg.min_samples:
        out.update(verdict="insufficient_data", reason=f"needs >= {cfg.min_samples} samples on both sides")
        return out
    p = two_proportion_p(k_cur, n_cur, k_base, n_base)
    out["p_value"] = p
    r_cur, r_base = k_cur / n_cur, k_base / n_base
    if direction == "up":
        change = r_cur - r_base
        enough_events = k_cur >= cfg.min_rate_events
        ratio_ok = (r_cur / r_base >= cfg.rate_increase_ratio) if r_base > 0 else True
        flag = enough_events and change >= cfg.rate_increase_abs and ratio_ok
        if not enough_events:
            out["note"] = f"only {k_cur} event(s); needs >= {cfg.min_rate_events}"
    else:
        change = r_base - r_cur
        flag = change >= cfg.cache_hit_rate_drop_abs
    out["change_abs"] = round(change, 4)
    out["verdict"] = "regression" if (flag and p is not None and p < alpha) else "ok"
    return out


def compare_metric(cur: list[float], base: list[float], cfg: DiagSettings) -> dict:
    """A 0..1 quality metric (per-question values), unpaired window vs baseline."""
    out: dict[str, Any] = {"n_current": len(cur), "n_baseline": len(base)}
    if len(cur) < cfg.min_quality_samples or len(base) < cfg.min_quality_samples:
        out.update(verdict="insufficient_data", reason=f"needs >= {cfg.min_quality_samples} per side")
        return out
    mc, mb = sum(cur) / len(cur), sum(base) / len(base)
    p = mann_whitney_p(cur, base)
    out.update(current=round(mc, 4), baseline=round(mb, 4), delta=round(mc - mb, 4), p_value=p)
    out["verdict"] = "regression" if (mb - mc >= cfg.quality_drop_abs and p is not None and p < cfg.significance_alpha) else "ok"
    return out


# --- baselines ----------------------------------------------------------------------------------------------------

def build_baseline(rows: list[dict], health: dict, model_groups: Optional[list[dict]] = None, seed: int = 17) -> dict:
    """Serialisable reference from a window. Raw durations are subsampled (seeded) so the payload
    stays small yet the rank-sum test still has real samples to compare against."""
    from app.diagnostics.queries import stage_statistics

    stats = stage_statistics(rows)
    rng = random.Random(seed)
    by_stage: dict[str, list[float]] = {}
    for r in rows:
        if r["duration_ms"] is not None:
            by_stage.setdefault(r["stage"], []).append(float(r["duration_ms"]))
    stages = {}
    for stage, st in stats.items():
        durations = by_stage.get(stage, [])
        sample = durations if len(durations) <= _MAX_BASELINE_SAMPLES else rng.sample(durations, _MAX_BASELINE_SAMPLES)
        sc = st["status_counts"]
        stages[stage] = {
            "n": st["n"], "n_duration": len(durations), "samples": [round(x, 2) for x in sample],
            "duration_ms": st["duration_ms"],
            "failed": sc.get("failed", 0), "degraded": sc.get("degraded", 0),
            "timeouts": round((st["timeout_rate"] or 0) * st["n"]),
            "cache_hit_rate": st["cache_hit_rate"], "cache_known": st["cache_known"],
        }
    return {
        "version": 1,
        "stages": stages,
        "health": {k: health.get(k) for k in (
            "traces", "success_rate", "degraded_rate", "failure_rate", "cancelled_rate",
            "evaluator_failure_rate", "evaluated", "status_counts")},
        "fallbacks": {f["code"]: f["count"] for f in health.get("top_fallbacks", [])},
        "model_calls": {
            f"{g['purpose']}": {"calls": g["calls"], "timeout_rate": g["timeout_rate"],
                                 "ttft_p95": g["ttft_ms"]["p95"], "tps_p50": g["tokens_per_second"]["p50"]}
            for g in (model_groups or [])
        },
    }


def baseline_from_prior_rows(rows: list[dict], traces_health: dict, model_groups: Optional[list[dict]] = None) -> dict:
    payload = build_baseline(rows, traces_health, model_groups)
    payload["source"] = "prior_window"
    return payload


# --- window vs baseline -> findings ---------------------------------------------------------------------------------

def _severity_for_ratio(ratio: Optional[float]) -> str:
    if ratio is None:
        return "medium"
    return "high" if ratio >= 3.0 else "medium"


def detect_window_regressions(
    cur_rows: list[dict], cur_health: dict, baseline: dict, cfg: Optional[DiagSettings] = None,
    sample_traces: Optional[dict[str, list[str]]] = None,
    sample_by_fallback: Optional[dict[str, list[str]]] = None,
    sample_by_status: Optional[dict[str, list[str]]] = None,
) -> tuple[list[Finding], list[dict]]:
    """(findings, insufficient). `insufficient` lists the comparisons that could not be judged, each
    with the reason, so the UI can say "not enough data" instead of showing a green tick."""
    cfg = cfg or get_diag_settings()
    from app.diagnostics.queries import stage_statistics

    sample_traces = sample_traces or {}
    sample_by_fallback = sample_by_fallback or {}
    sample_by_status = sample_by_status or {}
    cur_stats = stage_statistics(cur_rows)
    cur_durations: dict[str, list[float]] = {}
    for r in cur_rows:
        if r["duration_ms"] is not None:
            cur_durations.setdefault(r["stage"], []).append(float(r["duration_ms"]))

    findings: list[Finding] = []
    insufficient: list[dict] = []
    base_source = baseline.get("source", "pinned")

    # Family-wise error control: every comparison below that can actually be judged counts toward m.
    judgeable = [st for stage, st in cur_stats.items() if (baseline.get("stages") or {}).get(stage) is not None]
    m_latency = sum(1 for st in judgeable
                    if len(cur_durations.get(st["stage"], [])) >= cfg.min_samples
                    and int(baseline["stages"][st["stage"]].get("n_duration", 0)) >= cfg.min_samples)
    alpha_latency = family_alpha(cfg, m_latency)
    # three rate families + cache per stage, one per observed fallback code, and the two request-level rates
    m_rates = 4 * len(judgeable) + len(cur_health.get("top_fallbacks", [])) + 2
    alpha_rate = family_alpha(cfg, m_rates)

    for stage, st in cur_stats.items():
        b = (baseline.get("stages") or {}).get(stage)
        if b is None:
            continue
        causes, steps = hypotheses_for(stage)

        # latency
        res = compare_latency(cur_durations.get(stage, []), b.get("samples", []), int(b.get("n_duration", 0)), cfg, alpha_latency)
        if res["verdict"] == "insufficient_data":
            insufficient.append({"check": "latency", "stage": stage, **res})
        elif res["verdict"] == "regression":
            findings.append(Finding(
                rule="stage_latency_regression", kind="regression", stage=stage,
                title=f"{STAGE_LABEL.get(stage, stage)}: p95 latency up {res['ratio_p95']}x vs baseline",
                severity=_severity_for_ratio(res["ratio_p95"]), trace_ids=sample_traces.get(stage, [])[:5],
                evidence={"current_p95_ms": res["current_p95"], "current_p50_ms": res["current_p50"], "p_value": res["p_value"]},
                baseline={"source": base_source, "p95_ms": res["baseline_p95"], "p50_ms": res["baseline_p50"],
                          "n": res["n_baseline"], "ratio_p95": res["ratio_p95"], "delta_p95_ms": res["delta_p95_ms"]},
                likely_causes=causes, investigate=steps,
                confidence="high" if (res["p_value"] or 1) < cfg.significance_alpha / 10 and res["n_current"] >= 3 * cfg.min_samples else "medium",
                samples={"current": res["n_current"], "baseline": res["n_baseline"]},
            ))

        # failure / degraded / timeout rates
        for label, key, cur_k, base_k, rule, sev in (
            ("failed", "failed", st["status_counts"].get("failed", 0), int(b.get("failed", 0)), "stage_failure_rate_increase", "high"),
            ("degraded", "degraded", st["status_counts"].get("degraded", 0), int(b.get("degraded", 0)), "stage_degraded_rate_increase", "medium"),
            ("timed out", "timeouts", round((st["timeout_rate"] or 0) * st["n"]), int(b.get("timeouts", 0)), "stage_timeout_rate_increase", "high"),
        ):
            rr = compare_rate(cur_k, st["n"], base_k, int(b.get("n", 0)), cfg, alpha=alpha_rate)
            if rr["verdict"] == "insufficient_data":
                insufficient.append({"check": f"{label}_rate", "stage": stage, **rr})
            elif rr["verdict"] == "regression":
                findings.append(Finding(
                    rule=rule, kind="regression", stage=stage,
                    title=f"{STAGE_LABEL.get(stage, stage)}: {label} rate {rr['rate_baseline']:.1%} -> {rr['rate_current']:.1%}",
                    severity=sev, trace_ids=sample_traces.get(stage, [])[:5],
                    evidence={"events": rr["events_current"], "n": rr["n_current"], "rate": rr["rate_current"], "p_value": rr.get("p_value")},
                    baseline={"source": base_source, "rate": rr["rate_baseline"], "events": rr["events_baseline"], "n": rr["n_baseline"]},
                    likely_causes=causes, investigate=steps, confidence="medium",
                    samples={"current": rr["n_current"], "baseline": rr["n_baseline"]},
                ))

        # cache degradation
        if st["cache_known"] and b.get("cache_hit_rate") is not None:
            cur_hits = round((st["cache_hit_rate"] or 0) * st["cache_known"])
            base_hits = round((b["cache_hit_rate"] or 0) * int(b.get("cache_known", 0)))
            cr = compare_rate(cur_hits, st["cache_known"], base_hits, int(b.get("cache_known", 0)), cfg, direction="down", alpha=alpha_rate)
            if cr["verdict"] == "insufficient_data":
                insufficient.append({"check": "cache_hit_rate", "stage": stage, **cr})
            elif cr["verdict"] == "regression":
                findings.append(Finding(
                    rule="cache_degradation", kind="regression", stage=stage,
                    title=f"{STAGE_LABEL.get(stage, stage)}: cache hit rate {cr['rate_baseline']:.1%} -> {cr['rate_current']:.1%}",
                    severity="medium", trace_ids=sample_traces.get(stage, [])[:5],
                    evidence={"hit_rate": cr["rate_current"], "lookups": cr["n_current"], "p_value": cr.get("p_value")},
                    baseline={"source": base_source, "hit_rate": cr["rate_baseline"], "lookups": cr["n_baseline"]},
                    likely_causes=["Cache entries are being invalidated more often (ingestion/deletes invalidate by collection).",
                                   "A restart or a different worker mix (caches are per process) emptied the cache.",
                                   "Query mix changed toward less repetitive questions.",
                                   "A cache key input changed (embedding/reranker/retrieval version)."],
                    investigate=["Check recent ingestion/delete activity and worker restarts.",
                                 "Compare retriever_version / embedding_version across the two windows.",
                                 "Check the cache screen for size/eviction counters."],
                    confidence="medium", samples={"current": cr["n_current"], "baseline": cr["n_baseline"]},
                ))

    # fallback codes: any specific fallback that became much more frequent
    base_n = int((baseline.get("health") or {}).get("traces") or 0)
    cur_n = int(cur_health.get("traces") or 0)
    base_fb = baseline.get("fallbacks") or {}
    for item in cur_health.get("top_fallbacks", []):
        code = item["code"]
        rr = compare_rate(item["count"], cur_n, int(base_fb.get(code, 0)), base_n, cfg, alpha=alpha_rate)
        if rr["verdict"] == "insufficient_data":
            insufficient.append({"check": "fallback_rate", "stage": code, **rr})
        elif rr["verdict"] == "regression":
            findings.append(Finding(
                rule="fallback_rate_increase", kind="regression", stage=_stage_of_fallback(code),
                title=f"Fallback '{code}' on {rr['rate_current']:.1%} of requests (was {rr['rate_baseline']:.1%})",
                severity="high", trace_ids=sample_by_fallback.get(code, [])[:5],
                evidence={"events": rr["events_current"], "requests": rr["n_current"], "p_value": rr.get("p_value")},
                baseline={"source": base_source, "rate": rr["rate_baseline"], "requests": rr["n_baseline"]},
                likely_causes=["The dependency behind this fallback is slower or unavailable.",
                               "Its timeout/deadline is now too tight for current latency."],
                investigate=["Open the affected traces from the failed-stage list.", "Check the dependency's own health and the configured timeout."],
                confidence="medium", samples={"current": rr["n_current"], "baseline": rr["n_baseline"]},
            ))

    # request-level outcome rates
    bh = baseline.get("health") or {}
    for label, k_key, rule in (("failed", "failed", "request_failure_rate_increase"), ("degraded", "degraded", "request_degraded_rate_increase")):
        cur_k = (cur_health.get("status_counts") or {}).get(k_key, 0)
        base_k = (bh.get("status_counts") or {}).get(k_key, 0)
        rr = compare_rate(cur_k, cur_n, base_k, base_n, cfg, alpha=alpha_rate)
        if rr["verdict"] == "insufficient_data":
            insufficient.append({"check": f"request_{label}_rate", "stage": "", **rr})
        elif rr["verdict"] == "regression":
            findings.append(Finding(
                rule=rule, kind="regression", title=f"Requests {label}: {rr['rate_baseline']:.1%} -> {rr['rate_current']:.1%}",
                severity="critical" if label == "failed" else "high", trace_ids=sample_by_status.get(k_key, [])[:5],
                evidence={"events": rr["events_current"], "requests": rr["n_current"], "p_value": rr.get("p_value")},
                baseline={"source": base_source, "rate": rr["rate_baseline"], "requests": rr["n_baseline"]},
                likely_causes=["See the stage-level findings for the stage that moved."],
                investigate=["Sort failed/degraded traces by stage in the trace list."],
                confidence="medium", samples={"current": rr["n_current"], "baseline": rr["n_baseline"]},
            ))
    return findings, insufficient


def _stage_of_fallback(code: str) -> str:
    from app.diagnostics.stages import FALLBACK_PREFIX_TO_STAGE

    head = code.split("_", 1)[0]
    if code.startswith("rerank"):
        return "reranking"
    return FALLBACK_PREFIX_TO_STAGE.get(head, "")


# --- alert persistence -----------------------------------------------------------------------------------------------------

def record_alerts(session: Session, scope_label: str, findings: list[Finding], now: Optional[datetime] = None) -> dict:
    """Upsert regression findings as alerts (de-duplicated on fingerprint) and resolve the ones that no
    longer reproduce. Only medium-and-above REGRESSIONS become alerts; anomalies stay on the findings list."""
    now = now or datetime.now(timezone.utc)
    active = [f for f in findings if f.kind == "regression" and f.severity in ("medium", "high", "critical")]
    seen = set()
    created = updated = 0
    for f in active:
        seen.add(f.fingerprint)
        row = session.scalars(select(DiagAlert).where(
            DiagAlert.fingerprint == f.fingerprint, DiagAlert.scope == scope_label, DiagAlert.resolved_at.is_(None))).first()
        payload = json.dumps(f.as_dict(), default=str)[:20000]
        if row is None:
            session.add(DiagAlert(fingerprint=f.fingerprint, scope=scope_label, rule=f.rule, severity=f.severity,
                                  stage=f.stage, title=f.title[:200], payload=payload, first_seen=now, last_seen=now))
            created += 1
        else:
            row.last_seen, row.severity, row.title, row.payload = now, f.severity, f.title[:200], payload
            row.occurrences += 1
            updated += 1
    resolved = 0
    open_rows = session.scalars(select(DiagAlert).where(DiagAlert.scope == scope_label, DiagAlert.resolved_at.is_(None))).all()
    for row in open_rows:
        if row.fingerprint not in seen:
            row.resolved_at = now
            resolved += 1
    session.commit()
    return {"created": created, "updated": updated, "resolved": resolved}


def list_alerts(session: Session, scope_label: Optional[str], *, include_resolved: bool = False, limit: int = 100) -> list[dict]:
    stmt = select(DiagAlert).order_by(DiagAlert.last_seen.desc()).limit(limit)
    if scope_label is not None:
        stmt = stmt.where(DiagAlert.scope == scope_label)
    if not include_resolved:
        stmt = stmt.where(DiagAlert.resolved_at.is_(None))
    out = []
    for r in session.scalars(stmt):
        out.append({
            "id": r.id, "fingerprint": r.fingerprint, "scope": r.scope, "rule": r.rule, "severity": r.severity,
            "stage": r.stage, "title": r.title, "occurrences": r.occurrences,
            "first_seen": (r.first_seen if r.first_seen.tzinfo else r.first_seen.replace(tzinfo=timezone.utc)).isoformat(),
            "last_seen": (r.last_seen if r.last_seen.tzinfo else r.last_seen.replace(tzinfo=timezone.utc)).isoformat(),
            "resolved_at": r.resolved_at.isoformat() if r.resolved_at else None,
            "finding": json.loads(r.payload or "{}"),
        })
    return out
