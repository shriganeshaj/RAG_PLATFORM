"""Regression detection and the deterministic analyzer: they must fire on real change, stay silent on noise,
and refuse to judge from tiny samples."""
import json
import random

import pytest

from app.diagnostics import analyzer, regression
from app.diagnostics.config import DiagSettings
from app.diagnostics.queries import stage_statistics
from app.diagnostics.stats import mann_whitney_p, paired_delta_ci, percentile
from tests.diag_helpers import FakeDiagTrace, health_of, latency_rows, stage_row

CFG = DiagSettings()      # defaults: min_samples=30, ratio 1.5, floor 100 ms, alpha 0.01


# ─── statistics ─────────────────────────────────────────────────────────────────────────────────────

def test_rank_sum_test_separates_a_shifted_distribution_from_the_same_one():
    rng = random.Random(1)
    a = [rng.gauss(100, 10) for _ in range(60)]
    same = [rng.gauss(100, 10) for _ in range(60)]
    shifted = [rng.gauss(160, 10) for _ in range(60)]
    assert mann_whitney_p(a, same) > 0.05
    assert mann_whitney_p(a, shifted) < 1e-6


def test_rank_sum_test_refuses_tiny_samples_and_handles_all_identical_values():
    assert mann_whitney_p([1, 2, 3], [4, 5, 6]) is None
    assert mann_whitney_p([5.0] * 20, [5.0] * 20) == 1.0


def test_one_outlier_does_not_look_like_a_shift():
    base = [100.0 + i % 7 for i in range(50)]
    cur = list(base)
    cur[0] = 100000.0
    assert mann_whitney_p(base, cur) > 0.05


def test_paired_delta_ci_is_significant_only_when_the_interval_excludes_zero():
    a = [0.5] * 40
    b = [0.5] * 40
    assert paired_delta_ci(a, b)["significant"] is False
    c = [0.8 if i % 2 else 0.9 for i in range(40)]
    assert paired_delta_ci(a, c)["significant"] is True and paired_delta_ci(a, c)["delta"] > 0.3
    assert paired_delta_ci(a, [0.5] * 39) is None


# ─── latency comparison ────────────────────────────────────────────────────────────────────────────────

def _samples(mean, n, seed, spread=0.25):
    return [r["duration_ms"] for r in latency_rows("generation", n, mean, spread, seed)]


def test_a_real_latency_regression_is_flagged():
    res = regression.compare_latency(_samples(3000, 80, 2), _samples(1000, 80, 3), 80, CFG)
    assert res["verdict"] == "regression" and res["ratio_p95"] > 2 and res["p_value"] < CFG.significance_alpha


def test_the_same_distribution_with_different_noise_is_not_flagged_across_many_seeds():
    fired = sum(
        regression.compare_latency(_samples(1000, 60, s), _samples(1000, 60, s + 500), 60, CFG)["verdict"] == "regression"
        for s in range(40)
    )
    assert fired == 0


def test_a_big_ratio_on_a_tiny_absolute_change_is_not_flagged():
    cur = _samples(4, 80, 5, 0.05)         # ~4 ms
    base = _samples(2, 80, 6, 0.05)        # ~2 ms: 2x, but 2 ms
    res = regression.compare_latency(cur, base, 80, CFG)
    assert res["verdict"] == "ok" and res["ratio_p95"] >= 1.5


def test_too_few_samples_is_reported_as_insufficient_never_as_ok_or_regression():
    res = regression.compare_latency(_samples(9000, 10, 1), _samples(1000, 200, 2), 200, CFG)
    assert res["verdict"] == "insufficient_data" and "needs" in res["reason"]
    res2 = regression.compare_latency(_samples(9000, 200, 1), _samples(1000, 10, 2), 10, CFG)
    assert res2["verdict"] == "insufficient_data"


def test_rate_increase_needs_events_samples_and_significance():
    assert regression.compare_rate(12, 100, 1, 100, CFG)["verdict"] == "regression"
    # +7 points and 8x, but with 100 samples a side that is not yet beyond what chance produces at alpha=0.01
    assert regression.compare_rate(8, 100, 1, 100, CFG)["verdict"] == "ok"
    assert regression.compare_rate(2, 100, 0, 100, CFG)["verdict"] == "ok"                      # +2 pts: below the 5-pt floor
    few = regression.compare_rate(3, 10, 0, 10, CFG)
    assert few["verdict"] == "insufficient_data"
    assert regression.compare_rate(4, 100, 4, 100, CFG)["verdict"] == "ok"
    # not enough absolute events even though the rate jumped
    assert regression.compare_rate(4, 40, 0, 40, CFG)["verdict"] == "ok" and "event" in regression.compare_rate(4, 40, 0, 40, CFG).get("note", "event")


def test_cache_hit_rate_drop_is_detected_in_the_down_direction():
    assert regression.compare_rate(20, 100, 60, 100, CFG, direction="down")["verdict"] == "regression"
    assert regression.compare_rate(55, 100, 60, 100, CFG, direction="down")["verdict"] == "ok"


def test_quality_metric_comparison_respects_the_sample_floor():
    low = [0.5] * 25
    high = [0.9] * 25
    assert regression.compare_metric(low, high, CFG)["verdict"] == "regression"
    assert regression.compare_metric(low[:10], high[:10], CFG)["verdict"] == "insufficient_data"


# ─── window vs baseline → findings ────────────────────────────────────────────────────────────────────────────

def _baseline_from(rows, traces=None):
    traces = traces or [FakeDiagTrace(f"b{i}", status="success") for i in range(len({r["trace_id"] for r in rows}))]
    return regression.build_baseline(rows, health_of(traces, rows))


def test_window_regression_names_the_stage_and_carries_the_evidence_the_task_requires():
    base_rows = latency_rows("reranking", 80, 500, 0.2, 1)
    cur_rows = latency_rows("reranking", 80, 2000, 0.2, 2)
    findings, insufficient = regression.detect_window_regressions(
        cur_rows, health_of([], cur_rows), _baseline_from(base_rows), CFG, {"reranking": ["t1", "t2"]})
    f = next(x for x in findings if x.rule == "stage_latency_regression")
    d = f.as_dict()
    assert d["stage"] == "reranking" and d["severity"] in ("medium", "high")
    assert d["trace_ids"] == ["t1", "t2"]
    assert d["baseline"]["p95_ms"] and d["baseline"]["ratio_p95"] > 3 and d["evidence"]["current_p95_ms"]
    assert d["likely_causes"] and d["investigate"] and d["confidence"] in ("medium", "high")
    assert d["label"] == "hypothesis" and d["verified"] is False and d["kind"] == "regression"
    assert any("governor" in x.lower() or "endpoint" in x.lower() for x in d["investigate"])


def test_a_timeout_rate_increase_is_a_finding_and_a_stable_rate_is_not():
    base = [stage_row("reranking", 400, i=i) for i in range(100)]
    cur_bad = [stage_row("reranking", 400, status="degraded", timed_out=True, fallback="rerank_timeout", i=i) if i % 4 == 0
               else stage_row("reranking", 400, i=i) for i in range(100)]
    findings, _ = regression.detect_window_regressions(cur_bad, health_of([], cur_bad), _baseline_from(base), CFG)
    rules = {f.rule for f in findings}
    assert "stage_timeout_rate_increase" in rules and "stage_degraded_rate_increase" in rules
    same, _ = regression.detect_window_regressions(base, health_of([], base), _baseline_from(base), CFG)
    assert same == []


def test_cache_degradation_is_flagged_only_when_the_hit_rate_really_fell():
    base = [stage_row("retrieval", 100, cache="hit" if i % 2 else "miss", i=i) for i in range(100)]
    cur = [stage_row("retrieval", 100, cache="hit" if i % 10 == 0 else "miss", i=i) for i in range(100)]
    findings, _ = regression.detect_window_regressions(cur, health_of([], cur), _baseline_from(base), CFG)
    assert [f.rule for f in findings] == ["cache_degradation"]
    steady, _ = regression.detect_window_regressions(base, health_of([], base), _baseline_from(base), CFG)
    assert steady == []


def test_insufficient_comparisons_are_listed_not_hidden():
    base = latency_rows("generation", 100, 1000, 0.2, 1)
    cur = latency_rows("generation", 5, 9000, 0.2, 2)          # a dramatic change, but 5 samples
    findings, insufficient = regression.detect_window_regressions(cur, health_of([], cur), _baseline_from(base), CFG)
    assert findings == []
    assert any(i["stage"] == "generation" and i["check"] == "latency" and i["verdict"] == "insufficient_data" for i in insufficient)


def test_a_stage_absent_from_the_baseline_is_not_compared():
    base = latency_rows("generation", 60, 1000, 0.2, 1)
    cur = latency_rows("reranking", 60, 9000, 0.2, 2)
    findings, insufficient = regression.detect_window_regressions(cur, health_of([], cur), _baseline_from(base), CFG)
    assert findings == []
    assert not [i for i in insufficient if i["stage"] == "reranking"]       # no baseline for it: nothing to compare


def test_baseline_payload_is_json_serialisable_and_bounded():
    rows = latency_rows("generation", 2000, 1000, 0.3, 1)
    b = _baseline_from(rows)
    assert len(b["stages"]["generation"]["samples"]) == 500 and b["stages"]["generation"]["n"] == 2000
    json.dumps(b)


# ─── analyzer: anomaly rules ──────────────────────────────────────────────────────────────────────────────────────

def test_healthy_data_produces_no_findings():
    rng = random.Random(7)
    rows = []
    for i in range(120):          # a coherent window: every trace has every stage a real answered request has
        for stage, mean in (("query_validation", 5), ("embedding", 90), ("dense_retrieval", 60), ("retrieval", 300),
                            ("reranking", 500), ("generation", 2000), ("evaluation", 800)):
            rows.append(stage_row(stage, rng.lognormvariate(0, 0.15) * mean, trace_id=f"t{i}", queue=mean * 0.02))
    traces = [FakeDiagTrace(f"t{i}", request_ms=3000, pipeline_ms=2950) for i in range(120)]
    findings, _ = analyzer.analyze_window(rows, traces, health_of(traces, rows), [], CFG)
    assert findings == []


def test_a_tail_dominated_by_queueing_is_called_out_as_a_hypothesis_with_the_evidence():
    rows = latency_rows("reranking", 100, 400, 0.1, 1, queue=10.0)
    for i in range(20):      # the slowest requests are almost entirely waiting
        rows.append(stage_row("reranking", 5000 + i, queue=4500.0, i=900 + i))
    findings, _ = analyzer.analyze_window(rows, [], health_of([], rows), [], CFG)
    f = next(x for x in findings if x.rule == "tail_latency_is_queueing")
    assert f.stage == "reranking" and f.label == "hypothesis" and f.verified is False
    assert f.evidence["median_queue_share_in_tail"] >= 0.5 and f.trace_ids
    assert any("queue" in c.lower() or "governor" in c.lower() for c in f.likely_causes)


def test_slow_stage_with_queue_data_but_little_queueing_is_not_called_queueing():
    rows = latency_rows("reranking", 100, 2000, 0.4, 1, queue=20.0)
    findings, _ = analyzer.analyze_window(rows, [], health_of([], rows), [], CFG)
    assert not any(f.rule == "tail_latency_is_queueing" for f in findings)


def test_request_time_outside_any_stage_is_reported_when_stages_explain_little_of_it():
    traces = [FakeDiagTrace(f"t{i}", request_ms=10000, pipeline_ms=2000) for i in range(60)]
    findings, _ = analyzer.analyze_window([], traces, health_of(traces, []), [], CFG)
    f = next(x for x in findings if x.rule == "request_time_outside_stages")
    assert f.evidence["unaccounted_share"] >= 0.5 and f.confidence == "low"


def test_high_cache_hit_rate_without_a_latency_gain_is_flagged():
    rows = ([stage_row("retrieval", 1000 + i, cache="hit", i=i) for i in range(40)]
            + [stage_row("retrieval", 1100 + i, cache="miss", i=100 + i) for i in range(40)])
    findings, _ = analyzer.analyze_window(rows, [], health_of([], rows), [], CFG)
    f = next(x for x in findings if x.rule == "cache_hits_without_latency_gain")
    assert f.evidence["hit_rate"] == 0.5 and f.evidence["ratio"] > 0.8
    assert any("placement" in s.lower() or "lookup happens" in s.lower() for s in f.investigate)


def test_a_cache_that_really_saves_time_is_not_flagged():
    rows = ([stage_row("retrieval", 20 + i % 5, cache="hit", i=i) for i in range(40)]
            + [stage_row("retrieval", 1100 + i, cache="miss", i=100 + i) for i in range(40)])
    findings, _ = analyzer.analyze_window(rows, [], health_of([], rows), [], CFG)
    assert not any(f.rule == "cache_hits_without_latency_gain" for f in findings)


def test_reranker_degradation_uses_the_ledger_as_corroborating_evidence_not_as_proof():
    rows = [stage_row("reranking", 3000, status="degraded", timed_out=True, fallback="rerank_timeout", i=i) for i in range(15)]
    rows += [stage_row("reranking", 400, i=100 + i) for i in range(85)]
    group = {"purpose": "rerank", "calls": 120, "timeout_rate": 0.12, "provider_ms": {"p95": 2900.0}, "queue_ms": {"p95": 80.0}}
    findings, _ = analyzer.analyze_window(rows, [], health_of([], rows), [group], CFG)
    f = next(x for x in findings if x.rule == "reranker_degraded_or_timing_out")
    assert f.severity == "high" and f.evidence["ledger_provider_p95_ms"] == 2900.0 and f.label == "hypothesis"
    assert any("governor" in s.lower() for s in f.investigate)


def test_a_failing_retrieval_source_is_named():
    rows = [stage_row("sparse_retrieval", 5000, status="failed", timed_out=True, fallback="bm25_timeout", parent="retrieval", i=i) for i in range(10)]
    rows += [stage_row("sparse_retrieval", 10, parent="retrieval", i=100 + i) for i in range(90)]
    findings, _ = analyzer.analyze_window(rows, [], health_of([], rows), [], CFG)
    f = next(x for x in findings if x.rule == "retrieval_source_failing")
    assert f.stage == "sparse_retrieval" and f.evidence["fallback_reasons"] == {"bm25_timeout": 10}


def test_evaluator_failures_are_a_finding_and_note_that_the_gate_failed_closed():
    traces = [FakeDiagTrace(f"t{i}", evaluation_status="failed" if i < 12 else "ok") for i in range(100)]
    rows = [stage_row("evaluation", 800, status="failed", fallback="judge_unparseable", i=i) for i in range(12)]
    findings, _ = analyzer.analyze_window(rows, traces, health_of(traces, rows), [], CFG)
    f = next(x for x in findings if x.rule == "evaluator_failures")
    assert f.evidence["failed"] == 12 and any("fails closed" in c for c in f.likely_causes)


def test_a_few_failures_in_a_small_sample_do_not_alert():
    traces = [FakeDiagTrace(f"t{i}", evaluation_status="failed" if i < 3 else "ok") for i in range(10)]
    findings, _ = analyzer.analyze_window([], traces, health_of(traces, []), [], CFG)
    assert findings == []


def test_telemetry_gap_is_reported_when_expected_stages_are_missing_on_answered_traces():
    traces = [FakeDiagTrace(f"t{i}", outcome="answered") for i in range(40)]
    rows = [stage_row("generation", 500, trace_id=f"t{i}") for i in range(40)]      # no retrieval stages at all
    findings, _ = analyzer.analyze_window(rows, traces, health_of(traces, rows), [], CFG)
    f = next(x for x in findings if x.rule == "telemetry_gap")
    assert f.kind == "coverage" and "dense_retrieval" in f.evidence["missing_stage_counts"]


def test_cold_start_penalty_and_load_sensitivity_are_low_confidence_hypotheses():
    rows = latency_rows("generation", 60, 1000, 0.1, 1, cold=False, concurrency=1)
    rows += latency_rows("generation", 8, 4000, 0.1, 2, cold=True, concurrency=2)
    rows += latency_rows("generation", 12, 4000, 0.1, 3, cold=False, concurrency=8)
    findings, _ = analyzer.analyze_window(rows, [], health_of([], rows), [], CFG)
    got = {f.rule: f for f in findings}
    assert got["cold_start_penalty"].severity == "info" and got["latency_grows_with_concurrency"].confidence == "low"


def test_model_regressions_use_the_baseline_summary_and_are_capped_at_low_confidence():
    cur = [{"purpose": "generation", "calls": 80, "ttft_ms": {"p95": 3000.0}, "tokens_per_second": {"p50": 10.0}}]
    base = {"model_calls": {"generation": {"calls": 80, "ttft_p95": 800.0, "tps_p50": 40.0}}}
    findings, _ = analyzer.detect_model_regressions(cur, base, CFG)
    assert {f.rule for f in findings} == {"ttft_regression", "decode_throughput_regression"}
    assert all(f.confidence == "low" for f in findings)
    few = [{"purpose": "generation", "calls": 5, "ttft_ms": {"p95": 3000.0}, "tokens_per_second": {"p50": 10.0}}]
    f2, insuff = analyzer.detect_model_regressions(few, base, CFG)
    assert f2 == [] and insuff


# ─── alert persistence ────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def db(tmp_path):
    from app.db.sql import reset_for_tests, session_scope, init_db

    reset_for_tests(f"sqlite:///{tmp_path / 'alerts.db'}")
    init_db()
    with session_scope() as s:
        yield s


def _finding(rule="stage_latency_regression", stage="reranking", severity="high", kind="regression"):
    from app.diagnostics.findings import Finding

    return Finding(rule=rule, title="t", severity=severity, stage=stage, kind=kind)


def test_alerts_deduplicate_on_rule_and_stage_and_resolve_when_the_condition_clears(db):
    out1 = regression.record_alerts(db, "platform", [_finding()])
    out2 = regression.record_alerts(db, "platform", [_finding()])
    assert out1["created"] == 1 and out2["created"] == 0 and out2["updated"] == 1
    rows = regression.list_alerts(db, "platform")
    assert len(rows) == 1 and rows[0]["occurrences"] == 2
    out3 = regression.record_alerts(db, "platform", [])
    assert out3["resolved"] == 1 and regression.list_alerts(db, "platform") == []
    assert len(regression.list_alerts(db, "platform", include_resolved=True)) == 1


def test_only_medium_and_above_regressions_become_alerts_and_scopes_are_separate(db):
    regression.record_alerts(db, "tenant_a", [_finding(severity="low"), _finding(kind="anomaly"), _finding(rule="r2", stage="generation", severity="medium")])
    assert [a["rule"] for a in regression.list_alerts(db, "tenant_a")] == ["r2"]
    assert regression.list_alerts(db, "tenant_b") == []


# ─── family-wise false-positive control ──────────────────────────────────────────────────────────────────────────

STAGES_17 = ["query_validation", "query_rewriting", "retrieval", "embedding", "dense_retrieval", "sparse_retrieval", "exact_retrieval",
             "hybrid_fusion", "retrieval_expansion", "reranking", "candidate_filtering", "context_construction", "compression",
             "generation", "output_guard", "evaluation", "response_delivery"]


def _window(seed, n=36):
    """A window with all 17 stages, drawn from FIXED distributions (a stationary pipeline)."""
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        for k, stage in enumerate(STAGES_17):
            rows.append(stage_row(stage, rng.lognormvariate(0, 0.5) * (50 + 40 * k), trace_id=f"t{seed}-{i}"))
    return rows


def test_a_stationary_pipeline_does_not_trip_any_of_17_simultaneous_comparisons():
    """With a per-test alpha of 0.01 and 17 tests per window, ~15% of windows would raise a spurious flag.
    The family-corrected threshold has to bring that to ~0 over many windows."""
    spurious = 0
    for seed in range(40):
        base = _window(1000 + seed)
        cur = _window(2000 + seed)
        findings, _ = regression.detect_window_regressions(cur, health_of([], cur), _baseline_from(base), CFG)
        spurious += sum(1 for f in findings if f.rule == "stage_latency_regression")
    assert spurious == 0


def test_the_raw_p_values_alone_would_have_flagged_stationary_windows_so_the_correction_is_doing_work():
    """The control for the test above, on the quantity the correction acts on: across 40 windows of 17 stages from the
    SAME distributions, some stage's raw p-value dips below 0.01 in several windows (chance, ~16% of windows), while
    almost none dips below the family-corrected threshold."""
    min_p = []
    for seed in range(40):
        base, cur = _window(1000 + seed), _window(2000 + seed)
        ps = []
        for stage in STAGES_17:
            a = [r["duration_ms"] for r in cur if r["stage"] == stage]
            b = [r["duration_ms"] for r in base if r["stage"] == stage]
            ps.append(mann_whitney_p(a, b))
        min_p.append(min(ps))
    raw = sum(p < CFG.significance_alpha for p in min_p)
    corrected = sum(p < regression.family_alpha(CFG, 17) for p in min_p)
    # Fixed seeds, so deterministic: 6 of 40 windows (15%, theory 16%) dip below 0.01 by chance; the corrected
    # threshold passes 1 (theory: 40 x 17 x 0.0006 = 0.4 expected). The point is the order-of-magnitude gap.
    assert raw >= 4 and corrected <= 2 and raw >= 3 * corrected


def test_the_correction_does_not_hide_a_real_regression():
    base, cur = _window(7), _window(8)
    cur = [dict(r, duration_ms=r["duration_ms"] * 4) if r["stage"] == "reranking" else r for r in cur]
    findings, _ = regression.detect_window_regressions(cur, health_of([], cur), _baseline_from(base), CFG)
    assert [f.stage for f in findings if f.rule == "stage_latency_regression"] == ["reranking"]
    assert regression.family_alpha(CFG, 17) == pytest.approx(CFG.significance_alpha / 17)
    assert regression.family_alpha(CFG, 0) == CFG.significance_alpha
