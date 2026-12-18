"""Quality diagnostics built on GOLD labels, kept apart from LLM-judge scores.

The benchmark harness labels each question's gold evidence by anchored text (see
`services/evaluation/quality_eval.py`), so "was the right passage retrieved / kept / used" is a
string-match fact, not an opinion. The `judge_*` columns in the same rows are an LLM's opinion of the
answer. This module never feeds one into the other:

  * every gold-based number is named for what it is (`cand_fact_coverage`, `context_recall`, ...);
  * judge numbers live in their own section, labelled `basis: llm_judge`;
  * the only place they meet is the explicit `judge_vs_gold` disagreement count, which exists to show
    when the judge was more optimistic than the gold labels.

Everything is a pure function of report dicts (rows as written by the harness), so it is deterministic,
needs no model and no running server, and is testable with hand-built rows.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from typing import Any, Mapping, Optional

from app.diagnostics.config import DiagSettings, get_diag_settings
from app.diagnostics.findings import Finding, hypotheses_for
from app.diagnostics.regression import compare_latency, compare_rate
from app.diagnostics.stats import mann_whitney_p, paired_delta_ci, rate

# gold metrics (string-matched against anchored text) -> the stage that produces them
GOLD_METRICS: dict[str, str] = {
    "cand_fact_coverage": "hybrid_fusion", "cand_recall": "hybrid_fusion", "cand_hit_rate": "hybrid_fusion",
    "cand_mrr": "hybrid_fusion", "cand_ndcg": "hybrid_fusion",
    "rerank_fact_coverage": "reranking", "rerank_recall": "reranking", "rerank_mrr": "reranking",
    "rerank_ndcg": "reranking",
    "context_recall": "context_construction",
    "answer_fact_recall": "generation", "answer_correct": "generation",
    "citation_precision": "citation_validation", "citation_recall": "citation_validation",
}
JUDGE_METRICS = ("judge_faithfulness", "judge_answer_relevance", "judge_context_precision", "judge_context_recall")

#: benchmark row latency key -> stage
LATENCY_KEY_TO_STAGE: dict[str, str] = {
    "query_classification_ms": "query_rewriting", "spellcheck_ms": "query_rewriting", "rewrite_ms": "query_rewriting",
    "retrieval_planning_ms": "query_rewriting",
    "retrieval_ms": "retrieval", "retrieval_query_embedding_ms": "embedding", "retrieval_vector_search_ms": "dense_retrieval",
    "retrieval_bm25_search_ms": "sparse_retrieval", "retrieval_exact_search_ms": "exact_retrieval",
    "retrieval_fusion_ms": "hybrid_fusion", "rerank_ms": "reranking", "candidate_filter_ms": "candidate_filtering",
    "evidence_assembly_ms": "context_construction", "evidence_manifest_ms": "context_construction",
    "generation_ms": "generation", "claim_verification_ms": "claim_verification",
    "guardrail_output_ms": "output_guard", "evaluation_ms": "evaluation",
}

#: failure classes, in the order they are tested: each is the FIRST stage that explains the miss.
FAILURE_CLASSES: dict[str, tuple[str, str, list[str], list[str]]] = {
    # class -> (stage, title, likely causes, investigate)
    "gold_label_problem": ("", "No gold evidence is indexed for this question",
        ["The gold anchor text is not in the indexed corpus (document not ingested, or chunked away).",
         "The annotation is wrong."],
        ["Run the dataset validation; check the document is `ready` in the collection."]),
    "request_error": ("", "The benchmark request errored",
        ["The service or an upstream dependency failed during the run."], ["Open the trace id of the errored row."]),
    "retrieval_miss": ("hybrid_fusion", "Gold evidence was not within the top-k of the retrieved or reranked results",
        ["Dense and keyword search both missed it (embedding / tokenization / chunking).",
         "The candidate depth is too shallow for this question.",
         "A document/modality filter excluded it."],
        ["Check per-source ranks with scripts/diagnose_retrieval.py for this question.",
         "Compare dense / sparse / hybrid hit rates for the category."]),
    "reranker_dropped_gold": ("reranking", "Gold evidence was retrieved but the reranker pushed it out of the kept set",
        ["The rerank model scored the gold passage low.",
         "The reranker degraded to retrieval order, or its scores were miscalibrated."],
        ["Compare pre/post rerank order on this trace.", "Check rerank fallbacks and the reranker_version."]),
    "lost_between_rerank_and_context": ("context_construction", "Gold evidence survived reranking but is missing from the context sent to the model",
        ["The token allocator dropped the block to fit the window.",
         "Compression removed it, or the candidate pre-filter / diversity step discarded it."],
        ["Open the generation span's token_budget (dropped, levers) and compression stats.",
         "Check candidate_filter removals for this trace."]),
    "evidence_present_answer_wrong": ("generation", "The gold evidence was in the context but the answer is wrong",
        ["The prompt does not steer the model to the evidence.", "The model misread or truncated the answer.",
         "The string-match scorer is too strict (needs adjudication)."],
        ["Read the prompt and answer for this trace.", "Adjudicate whether the scorer or the model is wrong."]),
    "incorrect_abstention": ("generation", "The system abstained although the question is answerable",
        ["The relevance guardrail or quality gate refused despite adequate evidence.",
         "The evidence was not in the context, so abstaining was locally reasonable."],
        ["Check no_answer_reason / the gate decision, and whether the gold was in the context."]),
    "answered_unanswerable": ("generation", "The question has no answer in the corpus but the system answered",
        ["Retrieval returned plausible but irrelevant passages and the model did not decline."],
        ["Check the top relevance score vs the abstain threshold for this question."]),
}


def _num(x) -> Optional[float]:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x == x else None


def _b(x) -> Optional[bool]:
    return bool(x) if isinstance(x, bool) else None


# --- single report -> per-row classification --------------------------------------------------------------------

def classify_row(row: Mapping) -> list[str]:
    """Failure classes for one benchmark row ([] = nothing wrong). First entry is the primary class."""
    if row.get("error"):
        return ["request_error"]
    classes: list[str] = []
    answerable = bool(row.get("answerable"))
    if answerable:
        n_rel = _num(row.get("cand_n_relevant_in_corpus"))
        if n_rel is not None and n_rel == 0:
            return ["gold_label_problem"]
        correct = row.get("answer_correct")
        if correct is False:
            cand, rer, ctx = _num(row.get("cand_fact_coverage")), _num(row.get("rerank_fact_coverage")), _num(row.get("context_recall"))
            lost_at = _first_stage_without_gold(cand, rer, ctx)
            if row.get("abstained") or row.get("false_abstention"):
                classes.append("incorrect_abstention")
                if lost_at:
                    classes.append(lost_at)       # an abstention with no gold in view is explained by that loss
            else:
                classes.append(lost_at or "evidence_present_answer_wrong")
    else:
        if row.get("hallucinated_answer"):
            classes.append("answered_unanswerable")
    return classes


def _first_stage_without_gold(cand: Optional[float], rer: Optional[float], ctx: Optional[float]) -> str:
    """The gold evidence is tracked through three nested views of the same request:

        cand   gold coverage in the top-k of the RETRIEVAL order
        rer    gold coverage in the top-k after RERANKING
        ctx    gold coverage in the context the answer was built from

    Walking back from the context: if the gold is in the context, nothing upstream lost it (''). If it
    is not, the loss happened at the LAST stage that still had it: it was in the reranked list but not
    the context (allocation / compression / pre-filter), or in the retrieval order but not the reranked
    list (the reranker), or in neither (retrieval, at this k)."""
    if ctx is None or ctx >= 1.0:
        return ""
    if rer is not None and rer >= 1.0:
        return "lost_between_rerank_and_context"
    if cand is not None and cand >= 1.0:
        return "reranker_dropped_gold"
    return "retrieval_miss"


def _citation_flags(row: Mapping) -> list[str]:
    flags = []
    if row.get("answerable") and not row.get("abstained"):
        if (row.get("n_invalid") or 0) > 0:
            flags.append("invalid_citation")
        if row.get("n_markers") == 0 or row.get("uncited") is True:
            flags.append("missing_citation")
        if row.get("grounding_verified") is False or (_num(row.get("claim_support_rate")) is not None and _num(row.get("claim_support_rate")) < 1.0):
            flags.append("unsupported_claims")
    return flags


def diagnose_report(report: Mapping, cfg: Optional[DiagSettings] = None) -> dict:
    """Stage-attributed failure analysis of one benchmark report."""
    cfg = cfg or get_diag_settings()
    rows = [r for r in report.get("rows", []) if isinstance(r, Mapping)]
    answerable = [r for r in rows if r.get("answerable")]
    unanswerable = [r for r in rows if not r.get("answerable")]

    primary: Counter = Counter()
    secondary: Counter = Counter()
    examples: dict[str, list[dict]] = defaultdict(list)
    flags: Counter = Counter()
    for r in rows:
        cls = classify_row(r)
        if cls:
            primary[cls[0]] += 1
            for extra in cls[1:]:
                secondary[extra] += 1
            if len(examples[cls[0]]) < 5:
                examples[cls[0]].append({"id": r.get("id"), "category": r.get("category"), "trace_id": r.get("trace_id")})
        for f in _citation_flags(r):
            flags[f] += 1

    def mean(key: str, subset=None) -> Optional[float]:
        vals = [v for v in (_num(r.get(key)) for r in (subset if subset is not None else answerable)) if v is not None]
        return round(sum(vals) / len(vals), 4) if vals else None

    labelled = [r for r in answerable if (_num(r.get("cand_n_relevant_in_corpus")) or 0) > 0]
    funnel = [
        {"stage": "candidates", "metric": "cand_fact_coverage", "value": mean("cand_fact_coverage", labelled)},
        {"stage": "reranking", "metric": "rerank_fact_coverage", "value": mean("rerank_fact_coverage", labelled)},
        {"stage": "context", "metric": "context_recall", "value": mean("context_recall", labelled)},
        {"stage": "answer", "metric": "answer_fact_recall", "value": mean("answer_fact_recall", labelled)},
    ]
    prev = None
    for step in funnel:
        # value - previous: negative = gold lost at this step, positive = gained (the reranker can pull gold
        # in from beyond the top-k of the retrieval order, so "candidates" is not an upper bound).
        step["change_vs_previous"] = None if (prev is None or step["value"] is None) else round(step["value"] - prev, 4)
        prev = step["value"] if step["value"] is not None else prev

    judge_statuses = Counter(str(r.get("judge_status")) for r in rows if r.get("judge_status") is not None)
    eval_failed = sum(v for k, v in judge_statuses.items() if k not in ("ok", "None"))
    # The judge was happier than the gold labels: say so, do not average them together.
    disagree = [r for r in answerable if _num(r.get("judge_faithfulness")) is not None and _num(r["judge_faithfulness"]) >= 0.9
                and (r.get("answer_correct") is False and not r.get("abstained"))]

    gold = {
        "answer_accuracy": round(sum(1 for r in answerable if r.get("answer_correct")) / len(answerable), 4) if answerable else None,
        "answer_fact_recall": mean("answer_fact_recall"),
        "candidate_fact_coverage": mean("cand_fact_coverage", labelled),
        "rerank_fact_coverage": mean("rerank_fact_coverage", labelled),
        "context_recall": mean("context_recall", labelled),
        "citation_precision": mean("citation_precision"),
        "false_abstention_rate": rate(sum(1 for r in answerable if r.get("false_abstention")), len(answerable)),
        "hallucinated_answer_rate": rate(sum(1 for r in unanswerable if r.get("hallucinated_answer")), len(unanswerable)),
        "correct_abstention_rate": rate(sum(1 for r in unanswerable if r.get("abstention_correct")), len(unanswerable)),
    }
    judge = {k: mean(k) for k in JUDGE_METRICS}
    judge["basis"] = "llm_judge"
    judge["note"] = "An LLM's opinion of the answer. NOT gold retrieval relevance; never used to decide the failure classes above."

    findings = _report_findings(rows, answerable, unanswerable, primary, flags, eval_failed, disagree, labelled, cfg, examples)
    return {
        "label": report.get("label"), "profile": report.get("profile"), "k": report.get("k"),
        "questions": len(rows), "answerable": len(answerable), "unanswerable": len(unanswerable),
        "labelled_answerable": len(labelled), "gold_problems": primary.get("gold_label_problem", 0),
        "request_errors": primary.get("request_error", 0),
        "unscored": sum(1 for r in answerable if r.get("answer_fact_recall") is None),
        "gold": gold, "judge": judge,
        "judge_vs_gold": {"judge_faithfulness_ge_0.9_but_gold_wrong": len(disagree),
                          "ids": [r.get("id") for r in disagree[:10]]},
        "funnel": funnel,
        "failure_classes": {k: {"count": v, "stage": FAILURE_CLASSES[k][0], "title": FAILURE_CLASSES[k][1],
                                "examples": examples.get(k, [])} for k, v in primary.most_common()},
        "secondary_causes": dict(secondary),
        "citation_flags": dict(flags),
        "evaluation_failures": {"count": eval_failed, "statuses": dict(judge_statuses)},
        "findings": [f.as_dict() for f in findings],
        "basis_note": "Failure classes use gold labels only (anchored-text matches); judge scores are reported separately.",
    }


def _report_findings(rows, answerable, unanswerable, primary, flags, eval_failed, disagree, labelled, cfg, examples) -> list[Finding]:
    enough = len(answerable) >= cfg.min_quality_samples
    out: list[Finding] = []

    def add(rule: str, cls: str, count: int, denominator: int, severity: str, extra: Optional[dict] = None):
        stage, title, causes, steps = FAILURE_CLASSES[cls]
        share = count / denominator if denominator else 0
        out.append(Finding(
            rule=rule, kind="anomaly", stage=stage, title=f"{title}: {count} of {denominator} ({share:.0%})",
            severity=severity if enough else "info",
            trace_ids=[e["trace_id"] for e in examples.get(cls, []) if e.get("trace_id")][:5],
            evidence={"count": count, "denominator": denominator, "share": round(share, 4),
                      "question_ids": [e["id"] for e in examples.get(cls, [])], **(extra or {})},
            likely_causes=causes, investigate=steps,
            confidence="medium" if enough else "insufficient_data",
            samples={"answerable": len(answerable)},
        ))

    n_ans = len(answerable)
    if primary.get("retrieval_miss"):
        add("gold_missing_from_candidates", "retrieval_miss", primary["retrieval_miss"], n_ans, "high")
    if primary.get("reranker_dropped_gold"):
        add("reranker_ranking_degradation", "reranker_dropped_gold", primary["reranker_dropped_gold"], n_ans, "high")
    if primary.get("lost_between_rerank_and_context"):
        add("evidence_retrieved_but_missing_from_context", "lost_between_rerank_and_context",
            primary["lost_between_rerank_and_context"], n_ans, "high")
    if primary.get("evidence_present_answer_wrong"):
        add("evidence_present_answer_incorrect", "evidence_present_answer_wrong", primary["evidence_present_answer_wrong"], n_ans, "medium")
    if primary.get("incorrect_abstention"):
        add("incorrect_abstention", "incorrect_abstention", primary["incorrect_abstention"], n_ans, "high")
    if primary.get("answered_unanswerable"):
        add("answered_unanswerable", "answered_unanswerable", primary["answered_unanswerable"], len(unanswerable), "high")
    if primary.get("gold_label_problem"):
        add("missing_gold_labels", "gold_label_problem", primary["gold_label_problem"], n_ans, "medium")
    if primary.get("request_error"):
        add("benchmark_request_errors", "request_error", primary["request_error"], len(rows), "high")

    for flag, rule, title, stage in (
        ("invalid_citation", "invalid_citations", "answers with citation markers that resolve to nothing", "citation_validation"),
        ("missing_citation", "missing_citations", "answered questions with no citation markers", "citation_validation"),
        ("unsupported_claims", "unsupported_claims", "answers with unsupported claims (claim verifier)", "claim_verification"),
    ):
        if flags.get(flag):
            share = flags[flag] / n_ans if n_ans else 0
            causes, steps = hypotheses_for(stage)
            out.append(Finding(
                rule=rule, stage=stage, kind="anomaly", severity=("medium" if enough else "info"),
                title=f"{flags[flag]} of {n_ans} {title}",
                evidence={"count": flags[flag], "denominator": n_ans, "share": round(share, 4)},
                likely_causes=causes, investigate=steps, confidence="medium" if enough else "insufficient_data",
                samples={"answerable": n_ans},
            ))
    if eval_failed:
        causes, steps = hypotheses_for("evaluation")
        out.append(Finding(
            rule="evaluation_failures", stage="evaluation", kind="anomaly",
            title=f"The evaluator failed on {eval_failed} benchmark question(s)",
            severity="high" if enough and eval_failed / max(1, len(rows)) >= cfg.evaluator_failure_rate else "low",
            evidence={"count": eval_failed, "questions": len(rows)}, likely_causes=causes, investigate=steps,
            confidence="medium" if enough else "insufficient_data", samples={"questions": len(rows)},
        ))
    if disagree:
        out.append(Finding(
            rule="judge_more_optimistic_than_gold", stage="evaluation", kind="anomaly", severity="low",
            title=f"{len(disagree)} answer(s) the LLM judge rated >= 0.9 faithful are wrong by the gold labels",
            evidence={"count": len(disagree), "question_ids": [r.get("id") for r in disagree[:8]]},
            likely_causes=["The judge checks support in the context, not correctness against the corpus: an answer can be faithful to the wrong passage.",
                           "The gold scorer is stricter than the judge (needs adjudication)."],
            investigate=["Do not use judge scores as retrieval-relevance evidence; adjudicate these rows by hand."],
            confidence="medium", samples={"answerable": n_ans},
        ))
    return out


# --- two reports -> regression ----------------------------------------------------------------------------------------

def compare_reports(cur: Mapping, base: Mapping, cfg: Optional[DiagSettings] = None) -> dict:
    cfg = cfg or get_diag_settings()
    cur_rows = {r["id"]: r for r in cur.get("rows", []) if isinstance(r, Mapping) and r.get("id") and not r.get("error")}
    base_rows = {r["id"]: r for r in base.get("rows", []) if isinstance(r, Mapping) and r.get("id") and not r.get("error")}
    shared = sorted(set(cur_rows) & set(base_rows))

    notes: list[str] = []
    comparable = True
    for key in ("collection", "dataset", "k"):
        if cur.get(key) != base.get(key) and (cur.get(key) is not None or base.get(key) is not None):
            notes.append(f"{key} differs ({base.get(key)!r} vs {cur.get(key)!r}); metric deltas may reflect that, not the pipeline")
            if key in ("collection", "dataset"):
                comparable = False
    out: dict[str, Any] = {
        "current": {"label": cur.get("label"), "questions": len(cur_rows)},
        "baseline": {"label": base.get("label"), "questions": len(base_rows)},
        "paired_questions": len(shared), "comparable": comparable, "notes": notes,
        "gold": [], "judge": [], "latency": [], "rates": [], "versions_changed": _versions_diff(cur, base), "findings": [],
    }
    if len(shared) < cfg.min_quality_samples:
        out["verdict"] = "insufficient_data"
        out["reason"] = f"needs >= {cfg.min_quality_samples} questions answered in both runs (have {len(shared)})"
        return out

    findings: list[Finding] = []
    # Family-wise control: every gold metric is compared, so each interval is at the Bonferroni-corrected level.
    alpha_gold = cfg.significance_alpha / len(GOLD_METRICS)
    out["alpha_per_metric"] = alpha_gold
    for metric, stage in GOLD_METRICS.items():
        pairs = _pairs(cur_rows, base_rows, shared, metric, answerable_only=True)
        if len(pairs[0]) < cfg.min_quality_samples:
            continue
        ci = paired_delta_ci(pairs[1], pairs[0], alpha=alpha_gold)      # delta = current - baseline
        entry = {"metric": metric, "stage": stage, "n": ci["n"], "baseline": round(sum(pairs[1]) / len(pairs[1]), 4),
                 "current": round(sum(pairs[0]) / len(pairs[0]), 4), "delta": ci["delta"],
                 "ci": [ci["ci_lo"], ci["ci_hi"]], "significant": ci["significant"]}
        entry["verdict"] = "regression" if (ci["significant"] and -ci["delta"] >= cfg.quality_drop_abs) else (
            "improvement" if (ci["significant"] and ci["delta"] >= cfg.quality_drop_abs) else "no_significant_change")
        out["gold"].append(entry)
        if entry["verdict"] == "regression":
            causes, steps = hypotheses_for(stage)
            findings.append(Finding(
                rule="benchmark_gold_regression", kind="regression", stage=stage,
                title=f"{metric}: {entry['baseline']:.3f} -> {entry['current']:.3f} on {ci['n']} paired questions (gold labels)",
                severity="high" if -ci["delta"] >= 2 * cfg.quality_drop_abs else "medium",
                evidence={"delta": ci["delta"], "ci_95": [ci["ci_lo"], ci["ci_hi"]], "n": ci["n"]},
                baseline={"label": base.get("label"), "value": entry["baseline"]},
                likely_causes=causes, investigate=steps, confidence="high" if ci["n"] >= 3 * cfg.min_quality_samples else "medium",
                samples={"paired": ci["n"]},
            ))
    for metric in JUDGE_METRICS:
        pairs = _pairs(cur_rows, base_rows, shared, metric, answerable_only=True)
        if len(pairs[0]) >= cfg.min_quality_samples:
            ci = paired_delta_ci(pairs[1], pairs[0])
            out["judge"].append({"metric": metric, "basis": "llm_judge", "n": ci["n"], "delta": ci["delta"],
                                 "ci": [ci["ci_lo"], ci["ci_hi"]], "significant": ci["significant"]})

    # abstention / hallucination rates (two-proportion)
    for label, key, subset_ans, direction in (
        ("false abstention", "false_abstention", True, "up"), ("hallucinated answer to unanswerable", "hallucinated_answer", False, "up"),
    ):
        c_rows = [r for r in cur_rows.values() if bool(r.get("answerable")) == subset_ans]
        b_rows = [r for r in base_rows.values() if bool(r.get("answerable")) == subset_ans]
        rr = compare_rate(sum(1 for r in c_rows if r.get(key)), len(c_rows), sum(1 for r in b_rows if r.get(key)), len(b_rows), cfg, direction=direction)
        out["rates"].append({"metric": label, **rr})
        if rr["verdict"] == "regression":
            findings.append(Finding(
                rule="benchmark_abstention_regression", kind="regression", stage="generation",
                title=f"{label} rate {rr['rate_baseline']:.1%} -> {rr['rate_current']:.1%}", severity="high",
                evidence={"events": rr["events_current"], "n": rr["n_current"], "p_value": rr.get("p_value")},
                baseline={"label": base.get("label"), "rate": rr["rate_baseline"]},
                likely_causes=hypotheses_for("generation")[0], investigate=hypotheses_for("generation")[1],
                confidence="medium", samples={"current": rr["n_current"], "baseline": rr["n_baseline"]},
            ))

    # per-stage latency from the rows
    by_stage_cur: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    by_stage_base: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for rows_, sink in ((cur_rows, by_stage_cur), (base_rows, by_stage_base)):
        for r in rows_.values():
            for key, value in (r.get("latency_ms") or {}).items():
                stage = LATENCY_KEY_TO_STAGE.get(key)
                v = _num(value)
                if stage and v is not None and v > 0:
                    sink[stage][key].append(v)
    pairs_lat = [(st, k) for st in sorted(set(by_stage_cur) & set(by_stage_base))
                 for k in sorted(set(by_stage_cur[st]) & set(by_stage_base[st]))]
    alpha_lat = cfg.significance_alpha / max(1, len(pairs_lat))
    for stage, key in pairs_lat:
        c, b = by_stage_cur[stage][key], by_stage_base[stage][key]
        res = compare_latency(c, b, len(b), cfg, alpha_lat)
        out["latency"].append({"stage": stage, "key": key, **res})
        if res["verdict"] == "regression":
            causes, steps = hypotheses_for(stage)
            findings.append(Finding(
                rule="benchmark_latency_regression", kind="regression", stage=stage,
                title=f"{key}: p95 {res['baseline_p95']:.0f} -> {res['current_p95']:.0f} ms ({res['ratio_p95']}x) across the benchmark",
                severity="medium", evidence={"current_p95_ms": res["current_p95"], "p_value": res["p_value"]},
                baseline={"label": base.get("label"), "p95_ms": res["baseline_p95"]},
                likely_causes=causes, investigate=steps, confidence="medium",
                samples={"current": res["n_current"], "baseline": res["n_baseline"]},
            ))
    out["findings"] = [f.as_dict() for f in findings]
    # A change in WHAT THE SYSTEM ANSWERS (gold metrics, abstention) is a regression. A change in how long a stage
    # took is reported too, but on its own it is `latency_changed`: two runs of the very same configuration, half
    # an hour apart, differed 2.2x in query-embedding p95 on the shared BGE endpoint (see DIAGNOSTICS_FRAMEWORK.md),
    # which says something about the endpoint that day, not about the pipeline under test.
    answer_changed = any(f.rule in ("benchmark_gold_regression", "benchmark_abstention_regression") for f in findings)
    out["verdict"] = ("regression" if answer_changed
                      else "latency_changed" if findings else "no_regression_detected")
    return out


def _pairs(cur_rows, base_rows, shared, metric: str, answerable_only: bool):
    a, b = [], []
    for i in shared:
        rc, rb = cur_rows[i], base_rows[i]
        if answerable_only and not (rc.get("answerable") and rb.get("answerable")):
            continue
        if metric in GOLD_METRICS and (_num(rc.get("cand_n_relevant_in_corpus")) == 0 or _num(rb.get("cand_n_relevant_in_corpus")) == 0):
            continue                      # no gold evidence indexed on one side: not a pipeline comparison
        vc, vb = rc.get(metric), rb.get(metric)
        vc = float(vc) if isinstance(vc, bool) else _num(vc)
        vb = float(vb) if isinstance(vb, bool) else _num(vb)
        if vc is None or vb is None:
            continue
        a.append(vc)
        b.append(vb)
    return a, b


def _versions_diff(cur: Mapping, base: Mapping) -> dict:
    cv, bv = cur.get("versions") or {}, base.get("versions") or {}
    return {k: {"baseline": bv.get(k), "current": cv.get(k)} for k in sorted(set(cv) | set(bv)) if cv.get(k) != bv.get(k)}


# --- retrieval strategy (dense / sparse / hybrid) -----------------------------------------------------------------------

def analyze_strategies(report: Mapping, baseline: Optional[Mapping] = None, k: str = "5", cfg: Optional[DiagSettings] = None) -> dict:
    """Dense / BM25 / hybrid recall at k. Aggregates only (no per-question variance), so every statement
    here carries confidence 'low' and needs `n_questions >= min_quality_samples`."""
    cfg = cfg or get_diag_settings()
    strategies = report.get("strategies") or {}
    n = int(report.get("n_questions") or 0)
    out: dict[str, Any] = {"k": k, "n_questions": n, "strategies": {}, "findings": []}
    for name, s in strategies.items():
        m = ((s.get("at_k") or {}).get(k)) or {}
        out["strategies"][name] = {"hit_rate": m.get("hit_rate"), "recall": m.get("recall"), "mrr": m.get("mrr"),
                                   "ndcg": m.get("ndcg"), "fact_coverage": m.get("fact_coverage"),
                                   "latency_p95_ms": (s.get("latency_ms") or {}).get("p95"), "errors": s.get("errors")}
    if n < cfg.min_quality_samples:
        out["verdict"] = "insufficient_data"
        out["reason"] = f"needs >= {cfg.min_quality_samples} questions (have {n})"
        return out

    findings: list[Finding] = []
    dense = out["strategies"].get("dense", {}).get("hit_rate")
    sparse = out["strategies"].get("sparse", {}).get("hit_rate")
    hybrid_name = next((x for x in out["strategies"] if x.startswith("hybrid")), None)
    hybrid = out["strategies"].get(hybrid_name, {}).get("hit_rate") if hybrid_name else None
    if hybrid is not None and dense is not None and sparse is not None and hybrid + cfg.quality_drop_abs < max(dense, sparse):
        best = "dense" if dense >= sparse else "sparse"
        causes, steps = hypotheses_for("hybrid_fusion")
        findings.append(Finding(
            rule="hybrid_below_best_single_source", kind="anomaly", stage="hybrid_fusion", severity="medium",
            title=f"Hybrid hit@{k} {hybrid:.3f} is below {best}-only {max(dense, sparse):.3f}",
            evidence={"hybrid": hybrid, "dense": dense, "sparse": sparse, "k": k, "questions": n},
            likely_causes=causes, investigate=steps, confidence="low", samples={"questions": n},
        ))
    if baseline:
        bn = int(baseline.get("n_questions") or 0)
        for name, stage, rule in (("dense", "dense_retrieval", "dense_recall_degradation"),
                                  ("sparse", "sparse_retrieval", "bm25_recall_degradation")):
            cm = ((strategies.get(name) or {}).get("at_k") or {}).get(k) or {}
            bm = (((baseline.get("strategies") or {}).get(name) or {}).get("at_k") or {}).get(k) or {}
            _strategy_delta(findings, out, name, stage, rule, cm, bm, n, bn, cfg, k, baseline)
        hb = next((x for x in (baseline.get("strategies") or {}) if x.startswith("hybrid")), None)
        if hybrid_name and hb:
            cm = (strategies[hybrid_name].get("at_k") or {}).get(k) or {}
            bm = ((baseline["strategies"][hb]).get("at_k") or {}).get(k) or {}
            _strategy_delta(findings, out, "hybrid", "hybrid_fusion", "hybrid_fusion_regression", cm, bm, n, bn, cfg, k, baseline)
    out["findings"] = [f.as_dict() for f in findings]
    out["verdict"] = "regression" if any(f.kind == "regression" for f in findings) else "no_regression_detected"
    return out


def _strategy_delta(findings, out, name, stage, rule, cm, bm, n, bn, cfg, k, baseline):
    if bn < cfg.min_quality_samples:
        out.setdefault("insufficient", []).append({"strategy": name, "reason": f"baseline has {bn} questions"})
        return
    for metric in ("hit_rate", "recall"):
        c, b = _num(cm.get(metric)), _num(bm.get(metric))
        if c is None or b is None:
            continue
        out.setdefault("deltas", []).append({"strategy": name, "metric": metric, "baseline": b, "current": c, "delta": round(c - b, 4)})
        if b - c >= cfg.quality_drop_abs:
            causes, steps = hypotheses_for(stage)
            findings.append(Finding(
                rule=rule, kind="regression", stage=stage,
                title=f"{name} {metric}@{k}: {b:.3f} -> {c:.3f}",
                severity="high" if b - c >= 2 * cfg.quality_drop_abs else "medium",
                evidence={"current": c, "questions": n}, baseline={"value": b, "questions": bn, "label": baseline.get("collection")},
                likely_causes=causes, investigate=steps, confidence="low",
                samples={"current": n, "baseline": bn},
            ))


# --- live traces: signals, not gold ------------------------------------------------------------------------------------------

def live_quality_signals(rows: list[dict], traces: list) -> dict:
    """Quality signals visible without labels. Explicitly NOT retrieval relevance: they say whether the
    pipeline's own checks fired, not whether the answers were right."""
    claim_rows = [r for r in rows if r["stage"] == "claim_verification"]
    claims = unsupported = contradicted = repairs = invalid = 0
    for r in claim_rows:
        d = _detail_dict(r)
        claims += int(d.get("supported", 0) or 0) + int(d.get("unsupported", 0) or 0) + int(d.get("contradicted", 0) or 0)
        unsupported += int(d.get("unsupported", 0) or 0)
        contradicted += int(d.get("contradicted", 0) or 0)
        repairs += int(d.get("repair_attempts", 0) or 0)
        invalid += int(d.get("invalid_citations_removed", 0) or 0)
    outcomes = Counter(t.outcome for t in traces)
    n = len(traces)
    return {
        "basis": "pipeline self-checks (no gold labels)",
        "traces": n,
        "claim_verified_traces": len(claim_rows),
        "claims_checked": claims,
        "unsupported_claim_rate": rate(unsupported + contradicted, claims),
        "repairs": repairs,
        "invalid_citations_removed": invalid,
        "abstention_rate": rate(outcomes.get("abstained", 0), n),
        "gated_rate": rate(outcomes.get("gated", 0), n),
        "rejected_input_rate": rate(outcomes.get("rejected_input", 0), n),
        "outcomes": dict(outcomes),
        "note": "Whether an abstention was CORRECT cannot be known without labels; see the benchmark diagnosis for that.",
    }


def _detail_dict(r: dict) -> dict:
    try:
        return json.loads(r.get("detail") or "{}")
    except (TypeError, ValueError):
        return {}
