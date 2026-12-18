"""Quality diagnostics on GOLD labels, kept apart from LLM-judge scores; benchmark comparison; the
retrieval-strategy checks; and the existing benchmark harness reports they consume."""
import json
from pathlib import Path

import pytest

from app.diagnostics import quality
from app.diagnostics.config import DiagSettings

CFG = DiagSettings()


def row(i, **kw):
    base = {"id": f"q{i}", "category": "factual", "answerable": True, "abstained": False, "answer_correct": True,
            "answer_fact_recall": 1.0, "false_abstention": False, "abstention_correct": True,
            "cand_fact_coverage": 1.0, "cand_n_relevant_in_corpus": 2.0, "rerank_fact_coverage": 1.0,
            "context_recall": 1.0, "n_markers": 2, "n_invalid": 0, "uncited": False, "citation_precision": 1.0,
            "judge_faithfulness": 1.0, "judge_answer_relevance": 1.0, "judge_status": "ok", "trace_id": f"tr{i}",
            "latency_ms": {"retrieval_ms": 300.0, "rerank_ms": 500.0, "generation_ms": 2000.0}}
    base.update(kw)
    return base


def report(rows, **kw):
    return {"label": "r", "k": 5, "collection": "c", "dataset": "d", "rows": rows,
            "overall": {"n": len(rows)}, **kw}


# ─── per-row classification: the first stage that explains the miss ─────────────────────────────────

def test_gold_in_context_but_answer_wrong_is_a_generation_problem_not_retrieval():
    assert quality.classify_row(row(1, answer_correct=False)) == ["evidence_present_answer_wrong"]


def test_gold_lost_between_rerank_and_context_is_attributed_to_the_context_stage():
    assert quality.classify_row(row(1, answer_correct=False, context_recall=0.0)) == ["lost_between_rerank_and_context"]


def test_gold_in_retrieval_order_but_not_after_rerank_blames_the_reranker():
    r = row(1, answer_correct=False, rerank_fact_coverage=0.0, context_recall=0.0)
    assert quality.classify_row(r) == ["reranker_dropped_gold"]


def test_gold_nowhere_is_a_retrieval_miss():
    r = row(1, answer_correct=False, cand_fact_coverage=0.0, rerank_fact_coverage=0.0, context_recall=0.0)
    assert quality.classify_row(r) == ["retrieval_miss"]


def test_the_reranker_can_recover_what_retrieval_ranked_low_so_that_is_not_a_miss():
    r = row(1, answer_correct=False, cand_fact_coverage=0.0, rerank_fact_coverage=1.0, context_recall=1.0)
    assert quality.classify_row(r) == ["evidence_present_answer_wrong"]


def test_an_incorrect_abstention_names_both_the_abstention_and_where_the_evidence_was_lost():
    r = row(1, answer_correct=False, abstained=True, false_abstention=True, context_recall=0.0)
    assert quality.classify_row(r) == ["incorrect_abstention", "lost_between_rerank_and_context"]
    with_evidence = row(2, answer_correct=False, abstained=True, false_abstention=True)
    assert quality.classify_row(with_evidence) == ["incorrect_abstention"]


def test_answering_an_unanswerable_question_is_flagged_and_correct_abstention_is_not():
    assert quality.classify_row({"id": "u1", "answerable": False, "hallucinated_answer": True}) == ["answered_unanswerable"]
    assert quality.classify_row({"id": "u2", "answerable": False, "hallucinated_answer": False, "abstention_correct": True}) == []


def test_a_row_without_indexed_gold_is_a_label_problem_not_a_pipeline_failure():
    r = row(1, answer_correct=False, cand_n_relevant_in_corpus=0.0, cand_fact_coverage=0.0)
    assert quality.classify_row(r) == ["gold_label_problem"]


def test_errored_rows_are_request_errors():
    assert quality.classify_row({"id": "e", "answerable": True, "error": "HTTP 500"}) == ["request_error"]


def test_correct_answers_have_no_class():
    assert quality.classify_row(row(1)) == []


# ─── report diagnosis ───────────────────────────────────────────────────────────────────────────────────

def _mixed_report():
    rows = [row(i) for i in range(40)]
    rows[0] = row(0, answer_correct=False, cand_fact_coverage=0.0, rerank_fact_coverage=0.0, context_recall=0.0)
    rows[1] = row(1, answer_correct=False, context_recall=0.0)
    rows[2] = row(2, answer_correct=False)
    rows[3] = row(3, answer_correct=False, judge_faithfulness=0.95)
    rows[4] = row(4, n_invalid=2)
    rows[5] = row(5, n_markers=0, uncited=True)
    rows[6] = row(6, grounding_verified=False, claim_support_rate=0.5)
    rows[7] = row(7, judge_status="failed")
    rows += [{"id": f"u{i}", "category": "unanswerable", "answerable": False, "hallucinated_answer": i == 0,
              "abstention_correct": i != 0} for i in range(10)]
    return report(rows)


def test_diagnosis_separates_gold_from_judge_and_counts_each_failure_stage():
    d = quality.diagnose_report(_mixed_report())
    assert {k: v["count"] for k, v in d["failure_classes"].items()} == {
        "retrieval_miss": 1, "lost_between_rerank_and_context": 1, "evidence_present_answer_wrong": 2, "answered_unanswerable": 1}
    assert d["gold"]["answer_accuracy"] == pytest.approx(36 / 40, abs=1e-4)
    assert d["judge"]["basis"] == "llm_judge" and "NOT gold" in d["judge"]["note"]
    assert "judge_faithfulness" in d["judge"] and "judge_faithfulness" not in d["gold"]
    assert d["citation_flags"] == {"invalid_citation": 1, "missing_citation": 1, "unsupported_claims": 1}
    assert d["evaluation_failures"]["count"] == 1
    # the judge rated row 3 >= 0.9 while the gold labels say it is wrong
    assert d["judge_vs_gold"]["judge_faithfulness_ge_0.9_but_gold_wrong"] >= 1


def test_findings_name_the_stage_and_carry_the_task_fields():
    d = quality.diagnose_report(_mixed_report())
    by_rule = {f["rule"]: f for f in d["findings"]}
    lost = by_rule["evidence_retrieved_but_missing_from_context"]
    assert lost["stage"] == "context_construction" and lost["label"] == "hypothesis"
    assert lost["trace_ids"] == ["tr1"] and lost["likely_causes"] and lost["investigate"]
    assert any("token_budget" in s or "token allocator" in s.lower() or "compression" in s.lower() for s in lost["investigate"] + lost["likely_causes"])
    assert "evidence_present_answer_incorrect" in by_rule and "invalid_citations" in by_rule and "unsupported_claims" in by_rule


def test_the_funnel_reports_gold_coverage_at_each_stage_with_the_change_between_them():
    d = quality.diagnose_report(_mixed_report())
    assert [f["stage"] for f in d["funnel"]] == ["candidates", "reranking", "context", "answer"]
    assert d["funnel"][0]["change_vs_previous"] is None
    assert d["funnel"][2]["change_vs_previous"] < 0        # gold lost at the context step


def test_small_benchmarks_downgrade_findings_to_insufficient_data():
    rows = [row(i) for i in range(5)]
    rows[0] = row(0, answer_correct=False, context_recall=0.0)
    d = quality.diagnose_report(report(rows))
    f = d["findings"][0]
    assert f["severity"] == "info" and f["confidence"] == "insufficient_data"


def test_missing_gold_labels_are_counted_and_excluded_from_pipeline_metrics():
    rows = [row(i) for i in range(30)]
    rows[0] = row(0, answer_correct=False, cand_n_relevant_in_corpus=0.0, cand_fact_coverage=0.0,
                  rerank_fact_coverage=0.0, context_recall=0.0)
    d = quality.diagnose_report(report(rows))
    assert d["gold_problems"] == 1 and d["labelled_answerable"] == 29
    assert d["gold"]["candidate_fact_coverage"] == 1.0          # the unlabelled row did not drag retrieval down
    assert "retrieval_miss" not in d["failure_classes"]
    assert any(f["rule"] == "missing_gold_labels" for f in d["findings"])


def test_a_report_with_no_rows_does_not_crash():
    d = quality.diagnose_report({"rows": [], "overall": {}})
    assert d["questions"] == 0 and d["gold"]["answer_accuracy"] is None and d["findings"] == []


def test_rows_without_the_optional_fields_are_tolerated():
    d = quality.diagnose_report(report([{"id": "x", "answerable": True, "answer_correct": False}] * 3))
    assert d["questions"] == 3


# ─── comparing two benchmark runs ──────────────────────────────────────────────────────────────────────────

def test_a_real_drop_in_context_recall_is_a_regression_with_a_confidence_interval():
    base = report([row(i) for i in range(60)], label="before")
    cur = report([row(i, context_recall=0.0, answer_correct=False) if i % 3 == 0 else row(i) for i in range(60)], label="after")
    c = quality.compare_reports(cur, base)
    assert c["verdict"] == "regression" and c["paired_questions"] == 60
    entry = next(g for g in c["gold"] if g["metric"] == "context_recall")
    assert entry["verdict"] == "regression" and entry["ci"][1] < 0 and entry["delta"] < -0.2
    f = next(f for f in c["findings"] if f["rule"] == "benchmark_gold_regression" and "context_recall" in f["title"])
    assert f["stage"] == "context_construction" and f["baseline"]["label"] == "before"


def test_identical_runs_report_no_regression():
    rows = [row(i) for i in range(60)]
    c = quality.compare_reports(report(rows), report(rows))
    assert c["verdict"] == "no_regression_detected" and c["findings"] == []
    assert all(g["verdict"] == "no_significant_change" for g in c["gold"])


def test_judge_metrics_are_compared_separately_and_never_raise_a_gold_regression():
    base = report([row(i) for i in range(60)])
    cur = report([row(i, judge_faithfulness=0.2) for i in range(60)])
    c = quality.compare_reports(cur, base)
    assert c["verdict"] == "no_regression_detected"                   # the judge moved; the gold labels did not
    assert any(j["metric"] == "judge_faithfulness" and j["basis"] == "llm_judge" and j["significant"] for j in c["judge"])


def test_too_few_paired_questions_is_insufficient_data():
    c = quality.compare_reports(report([row(i) for i in range(10)]), report([row(i) for i in range(10)]))
    assert c["verdict"] == "insufficient_data" and "needs" in c["reason"]


def test_runs_over_different_datasets_are_marked_not_comparable():
    a, b = report([row(i) for i in range(40)], dataset="x"), report([row(i) for i in range(40)], dataset="y")
    c = quality.compare_reports(a, b)
    assert c["comparable"] is False and any("dataset" in n for n in c["notes"])


def test_unlabelled_questions_on_either_side_are_excluded_from_gold_pairs():
    base = report([row(i) for i in range(40)])
    cur = report([row(i, cand_n_relevant_in_corpus=0.0, context_recall=0.0) if i < 10 else row(i) for i in range(40)])
    c = quality.compare_reports(cur, base)
    entry = next(g for g in c["gold"] if g["metric"] == "context_recall")
    assert entry["n"] == 30


def test_per_stage_latency_regression_across_the_benchmark_uses_the_rows():
    base = report([row(i, latency_ms={"rerank_ms": 400.0 + i, "generation_ms": 2000.0}) for i in range(60)])
    cur = report([row(i, latency_ms={"rerank_ms": 3000.0 + i, "generation_ms": 2000.0}) for i in range(60)])
    c = quality.compare_reports(cur, base)
    f = next(f for f in c["findings"] if f["rule"] == "benchmark_latency_regression")
    assert f["stage"] == "reranking" and f["evidence"]["current_p95_ms"] > 2500
    # the answers did not change: this is a latency change, not an answer-quality regression
    assert c["verdict"] == "latency_changed"
    worse = report([row(i, context_recall=0.0, answer_correct=False, latency_ms={"rerank_ms": 3000.0 + i}) for i in range(60)])
    assert quality.compare_reports(worse, base)["verdict"] == "regression"
    assert not any(f["stage"] == "generation" for f in c["findings"] if f["rule"] == "benchmark_latency_regression")


def test_a_false_abstention_rate_jump_is_flagged():
    base = report([row(i) for i in range(80)])
    cur = report([row(i, false_abstention=True, abstained=True, answer_correct=False) if i < 25 else row(i) for i in range(80)])
    c = quality.compare_reports(cur, base)
    assert any(f["rule"] == "benchmark_abstention_regression" for f in c["findings"])


# ─── dense / sparse / hybrid ─────────────────────────────────────────────────────────────────────────────────

def strat(dense, sparse, hybrid, n=63):
    mk = lambda hit: {"at_k": {"5": {"hit_rate": hit, "recall": hit}}}
    return {"n_questions": n, "strategies": {"dense": mk(dense), "sparse": mk(sparse), "hybrid_rrf": mk(hybrid)}}


def test_hybrid_below_its_best_source_is_flagged_as_a_fusion_hypothesis():
    a = quality.analyze_strategies(strat(0.7, 0.9, 0.7))
    f = next(x for x in a["findings"] if x["rule"] == "hybrid_below_best_single_source")
    assert f["stage"] == "hybrid_fusion" and f["confidence"] == "low"
    assert quality.analyze_strategies(strat(0.7, 0.8, 0.9))["findings"] == []


def test_dense_and_bm25_recall_degradations_are_found_against_a_baseline_report():
    cur, base = strat(0.5, 0.6, 0.7), strat(0.8, 0.9, 0.9)
    a = quality.analyze_strategies(cur, base)
    assert {f["rule"] for f in a["findings"] if f["kind"] == "regression"} == {
        "dense_recall_degradation", "bm25_recall_degradation", "hybrid_fusion_regression"}
    assert quality.analyze_strategies(base, base)["findings"] == []


def test_strategy_checks_need_enough_questions():
    a = quality.analyze_strategies(strat(0.1, 0.9, 0.1, n=5))
    assert a["verdict"] == "insufficient_data" and a["findings"] == []


# ─── live signals ──────────────────────────────────────────────────────────────────────────────────────────────

def test_live_signals_are_labelled_as_self_checks_not_gold():
    from tests.diag_helpers import FakeDiagTrace, stage_row

    rows = [stage_row("claim_verification", 500, detail={"supported": 3, "unsupported": 1, "contradicted": 0, "repair_attempts": 1,
                                                          "invalid_citations_removed": 2}, i=i) for i in range(4)]
    traces = [FakeDiagTrace(f"t{i}", outcome="abstained" if i == 0 else "answered") for i in range(4)]
    s = quality.live_quality_signals(rows, traces)
    assert s["unsupported_claim_rate"] == 0.25 and s["invalid_citations_removed"] == 8 and s["abstention_rate"] == 0.25
    assert "no gold labels" in s["basis"] and "CORRECT" in s["note"]


# ─── the real harness output ────────────────────────────────────────────────────────────────────────────────────────

REAL = Path(__file__).resolve().parents[1] / "benchmarks" / "ai_collection" / "results"


@pytest.mark.skipif(not (REAL / "final-default-r3.json").exists(), reason="benchmark report not present")
def test_the_existing_76_question_report_diagnoses_consistently_with_its_own_aggregates():
    data = json.loads((REAL / "final-default-r3.json").read_text(encoding="utf-8"))
    d = quality.diagnose_report(data)
    assert d["questions"] == 76 and d["answerable"] == 63
    # the harness's own aggregate and this independent recomputation agree
    assert d["gold"]["answer_accuracy"] == data["overall"]["answer_accuracy"]
    wrong = round((1 - d["gold"]["answer_accuracy"]) * 63)
    classified = sum(v["count"] for k, v in d["failure_classes"].items() if k != "answered_unanswerable")
    assert classified == wrong
