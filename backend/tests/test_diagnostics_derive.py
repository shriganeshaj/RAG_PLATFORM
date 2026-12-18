"""Stage-record derivation: the pure function that turns a trace + model calls into stage records.

Covers the shapes the task names: missing telemetry, failed stages, timed-out stages, cancelled
requests, fallback execution - plus the non-leakage guarantee and the LangGraph naming variants.
"""
import json

from app.diagnostics.derive import TraceMeta, derive, span_status
from app.diagnostics.stages import REQUIRED_STAGES, StageStatus, base_span_name, stage_for_span
from tests.diag_helpers import T0, call, healthy_trace, span


def by_stage(derived):
    return {s.stage: s for s in derived.stages}


# ─── healthy path ───────────────────────────────────────────────────────────────────────────

def test_a_healthy_trace_covers_thirteen_of_the_fifteen_stages_and_is_a_success():
    d = derive(healthy_trace(), [call("generation", ttft_ms=300.0)], TraceMeta(tenant_id="ta"))
    stages = by_stage(d)
    # response_delivery is stamped later from the HTTP request, and exact-identifier retrieval only runs when the
    # question contains an identifier-like phrase; every other required stage is derivable from the trace.
    missing = {s for s in REQUIRED_STAGES if s not in stages}
    assert missing == {"exact_retrieval", "response_delivery"}
    assert d.summary["status"] == "success"
    assert d.summary["outcome"] == "answered"
    assert d.summary["failed_stage"] == ""
    assert all(s.status in (StageStatus.SUCCESS,) for s in d.stages)


def test_every_stage_carries_start_end_duration_and_counts():
    d = derive(healthy_trace(), [], TraceMeta())
    rr = by_stage(d)["reranking"]
    assert rr.start_ts == T0 + 0.40 and rr.end_ts == T0 + 0.90
    assert rr.duration_ms == 500.0
    assert (rr.input_count, rr.output_count) == (18, 5)
    assert rr.deadline_ms == 3000.0
    assert rr.model == "llm" and rr.config_version == "rr1"
    assert rr.cache == "miss"


def test_retrieval_sub_stages_are_derived_with_durations_counts_and_approximate_placement():
    s = by_stage(derive(healthy_trace(), [], TraceMeta()))
    assert s["embedding"].duration_ms == 90.0 and s["embedding"].model == "bge-m3"
    assert s["embedding"].config_version == "e1"
    assert s["dense_retrieval"].output_count == 20 and s["sparse_retrieval"].output_count == 20
    assert s["hybrid_fusion"].output_count == 25
    for name in ("embedding", "dense_retrieval", "sparse_retrieval", "hybrid_fusion"):
        assert s[name].parent == "retrieval"
        assert s[name].ts_basis == "approximate"       # placed inside the parent, never claimed as measured
    assert s["retrieval"].ts_basis == "measured"
    assert s["dense_retrieval"].detail["filtered"] is False


def test_a_document_filter_tags_the_vector_stage_as_filtered():
    tr = healthy_trace()
    tr.spans["retrieval"].data["filters"] = {"collection_id": "c", "document_id": "d1", "modalities": None}
    s = by_stage(derive(tr, [], TraceMeta()))
    assert s["dense_retrieval"].detail["filtered"] is True and s["retrieval"].detail["filtered"] is True


def test_compression_and_token_allocation_stage_comes_from_the_generation_span():
    c = by_stage(derive(healthy_trace(), [], TraceMeta()))["compression"]
    assert (c.input_count, c.output_count) == (5, 5)
    assert c.duration_ms == 10.0 and c.detail["tokens_before"] == 900 and c.parent == "generation"


def test_dropping_protected_evidence_for_the_token_budget_is_degraded_but_ordinary_dropping_is_not():
    ok = healthy_trace()
    ok.spans["generation"].data["token_budget"].update({"blocks_in": 8, "blocks_kept": 5, "dropped": [1, 2, 3]})
    assert by_stage(derive(ok, [], TraceMeta()))["compression"].status == StageStatus.SUCCESS
    bad = healthy_trace()
    bad.spans["generation"].data["token_budget"].update({"blocks_in": 8, "blocks_kept": 4, "protected_dropped": [7]})
    c = by_stage(derive(bad, [], TraceMeta()))["compression"]
    assert c.status == StageStatus.DEGRADED and c.fallback_reason == "protected_evidence_dropped"


# ─── fallback / degraded execution ──────────────────────────────────────────────────────────────

def test_a_bm25_timeout_degrades_retrieval_and_fails_the_sparse_stage_with_its_reason():
    tr = healthy_trace()
    tr.spans["retrieval"].data["fallbacks"] = ["bm25_timeout"]
    s = by_stage(derive(tr, [], TraceMeta()))
    assert s["retrieval"].status == StageStatus.DEGRADED and s["retrieval"].timed_out
    assert s["sparse_retrieval"].status == StageStatus.FAILED
    assert s["sparse_retrieval"].fallback_reason == "bm25_timeout" and s["sparse_retrieval"].timed_out
    assert s["dense_retrieval"].status == StageStatus.SUCCESS
    d = derive(tr, [], TraceMeta())
    assert d.summary["status"] == "degraded"            # never reported as a plain success
    assert "retrieval" in d.summary["degraded_stages"] and "bm25_timeout" in d.summary["fallbacks"]


def test_a_fallback_for_a_source_with_no_recorded_duration_still_creates_its_stage():
    tr = healthy_trace()
    del tr.spans["retrieval"].data["timings_ms"]["bm25_search"]
    tr.spans["retrieval"].data["fallbacks"] = ["bm25_error"]
    sparse = by_stage(derive(tr, [], TraceMeta()))["sparse_retrieval"]
    assert sparse.status == StageStatus.FAILED and sparse.duration_ms is None and sparse.ts_basis == "duration_only"


def test_rerank_that_fell_back_to_retrieval_order_is_degraded_not_success():
    tr = healthy_trace()
    tr.spans["rerank"].data.update({"status": "degraded", "fallbacks": ["rerank_timeout"], "outcome": "timed_out"})
    rr = by_stage(derive(tr, [], TraceMeta()))["reranking"]
    assert rr.status == StageStatus.DEGRADED and rr.timed_out and rr.fallback_reason == "rerank_timeout"
    assert derive(tr, [], TraceMeta()).summary["status"] == "degraded"


def test_a_model_call_that_timed_out_marks_its_stage_timed_out_and_not_a_clean_success():
    d = derive(healthy_trace(), [call("rerank", outcome="timed_out", status="error", deadline_ms=3000.0, attempts=2)], TraceMeta())
    rr = by_stage(d)["reranking"]
    assert rr.timed_out and rr.status == StageStatus.DEGRADED
    assert rr.retries == 1 and rr.deadline_ms == 3000.0


def test_generation_that_needed_the_fallback_model_call_is_degraded():
    d = derive(healthy_trace(), [call("generation"), call("generation_fallback")], TraceMeta())
    g = by_stage(d)["generation"]
    assert g.status == StageStatus.DEGRADED and g.fallback_reason == "generation_fallback"


# ─── failed stages ──────────────────────────────────────────────────────────────────────────────────

def test_a_span_with_an_error_is_a_failed_stage_and_a_failed_core_stage_fails_the_request():
    tr = healthy_trace()
    tr.spans["generation"].data = {"error": "model unavailable", "answer": "partial"}
    d = derive(tr, [], TraceMeta())
    assert by_stage(d)["generation"].status == StageStatus.FAILED
    assert d.summary["status"] == "failed" and d.summary["failed_stage"] == "generation" and d.summary["outcome"] == "failed"


def test_an_optional_node_failure_the_pipeline_survived_degrades_the_request_without_failing_it():
    tr = healthy_trace()
    tr.spans["rerank"].data = {"error": "boom", "skipped": True}     # the LangGraph failure-policy shape
    d = derive(tr, [], TraceMeta())
    rr = by_stage(d)["reranking"]
    assert rr.status == StageStatus.FAILED and rr.detail["continued"] is True
    assert d.summary["status"] == "degraded" and d.summary["failed_stage"] == "reranking"


def test_an_evaluator_failure_is_a_failed_evaluation_stage_with_its_reason():
    tr = healthy_trace()
    tr.spans["evaluation"].data = {"metrics": {"evaluation_status": "failed", "evaluation_error": "faithfulness_judge_unparseable"}}
    d = derive(tr, [], TraceMeta())
    ev = by_stage(d)["evaluation"]
    assert ev.status == StageStatus.FAILED and ev.fallback_reason == "faithfulness_judge_unparseable"
    assert d.summary["evaluation_status"] == "failed" and d.summary["status"] == "degraded"


# ─── cancelled / aborted requests ───────────────────────────────────────────────────────────────────

def test_a_span_that_never_closed_on_an_aborted_request_is_failed_and_the_request_failed():
    tr = healthy_trace()
    tr.spans["generation"].end_ts = None
    del tr.spans["claim_verification"], tr.spans["evaluation"], tr.spans["guardrail_output"]
    d = derive(tr, [], TraceMeta(terminal="aborted", abort_reason="TimeoutError"))
    g = by_stage(d)["generation"]
    assert g.status == StageStatus.FAILED and g.fallback_reason == "span_not_closed" and g.end_ts is None
    assert d.summary["status"] == "failed" and d.summary["abort_reason"] == "TimeoutError"
    assert d.summary["terminal"] == "aborted"


def test_a_cancelled_request_marks_the_running_stage_cancelled_not_failed():
    tr = healthy_trace()
    tr.spans["generation"].end_ts = None
    del tr.spans["claim_verification"], tr.spans["evaluation"], tr.spans["guardrail_output"]
    d = derive(tr, [], TraceMeta(terminal="cancelled"))
    assert by_stage(d)["generation"].status == StageStatus.CANCELLED
    assert d.summary["status"] == "cancelled" and d.summary["outcome"] == "cancelled"


def test_a_generation_span_flagged_cancelled_cancels_the_request_even_without_meta():
    tr = healthy_trace()
    tr.spans["generation"].data = {"answer": "partial", "cancelled": True}
    d = derive(tr, [], TraceMeta())
    assert by_stage(d)["generation"].status == StageStatus.CANCELLED and d.summary["status"] == "cancelled"


# ─── missing telemetry ────────────────────────────────────────────────────────────────────────────────

def test_a_trace_with_no_spans_yields_no_stages_and_does_not_crash():
    tr = healthy_trace()
    tr.spans = {}
    d = derive(tr, [], TraceMeta())
    assert d.stages == [] and d.summary["stages_observed"] == 0 and d.summary["required_observed"] == 0
    assert d.summary["status"] == "success"            # nothing observed is not evidence of failure ...
    assert d.summary["outcome"] == "abstained"          # ... and is visible as a coverage gap, never a green claim


def test_malformed_span_data_is_tolerated():
    tr = healthy_trace()
    tr.spans["retrieval"].data = {"timings_ms": "not-a-dict", "counts": None, "fallbacks": "oops", "chunk_count": "many"}
    tr.spans["rerank"].data = {"candidates_in": float("nan"), "fallbacks": None, "status": 5}
    d = derive(tr, [], TraceMeta())
    assert any(s.stage == "retrieval" for s in d.stages)


def test_unmapped_spans_still_appear_as_their_own_stage():
    tr = healthy_trace()
    span(tr, "brand_new_stage", 4.0, 4.5)
    assert "brand_new_stage" in by_stage(derive(tr, [], TraceMeta()))


# ─── guardrails are decisions, not faults ───────────────────────────────────────────────────────────────

def test_an_input_the_guardrail_rejected_is_a_successful_stage_and_a_rejected_outcome():
    tr = Trace_for_block()
    d = derive(tr, [], TraceMeta())
    assert by_stage(d)["query_validation"].status == StageStatus.SUCCESS
    assert d.summary["outcome"] == "rejected_input" and d.summary["status"] == "success"


def Trace_for_block():
    from app.models.schemas import ExecutionMode, Trace

    tr = Trace(trace_id="t_block", query="x", collection_id="coll_a", mode=ExecutionMode.SYNC, blocked=True)
    span(tr, "guardrail_input", 0, 0.01, action="block", reason="injection_rejected", stage="input")
    return tr


def test_a_guardrail_outage_is_a_failed_validation_stage():
    status, reason, _, _ = span_status("guardrail_input", {"action": "error", "reason": "service_down"}, True, False)
    assert status == StageStatus.FAILED and reason == "service_down"


# ─── queue / retry / execution split ────────────────────────────────────────────────────────────────────────

def test_queue_retry_and_execution_are_separated_for_a_model_call_stage():
    d = derive(healthy_trace(), [call("rerank", queue_ms=300.0, retry_ms=200.0, attempts=2, provider_ms=100.0, total_ms=400.0)], TraceMeta())
    rr = by_stage(d)["reranking"]
    # ledger queue_ms (300) INCLUDES the 200 ms retry back-off: pure queue = 100
    assert rr.retry_ms == 200.0
    assert rr.queue_ms == 100.0 or rr.queue_ms == 100
    assert rr.execution_ms == rr.duration_ms - rr.queue_ms


def test_calls_in_one_logical_pass_overlap_so_the_critical_path_takes_the_slowest_not_the_sum():
    calls = [call("rerank", queue_ms=50.0, request_id="p1"), call("rerank", queue_ms=80.0, request_id="p1"),
             call("rerank", queue_ms=30.0, request_id="p2")]
    rr = by_stage(derive(healthy_trace(), calls, TraceMeta()))["reranking"]
    assert rr.queue_ms == 110.0        # max(50, 80) for pass p1 + 30 for pass p2
    assert rr.model_calls == 3


def test_generation_records_ttft_and_throughput_from_the_ledger():
    d = derive(healthy_trace(), [call("generation", ttft_ms=420.0, tokens_per_second=33.0, completion_tokens=120)], TraceMeta())
    g = by_stage(d)["generation"]
    assert g.detail["ttft_ms"] == 420.0 and g.detail["tokens_per_second"] == 33.0 and g.output_count == 120


# ─── no confidential content ─────────────────────────────────────────────────────────────────────────────

def test_no_prompt_answer_or_chunk_text_reaches_the_records():
    d = derive(healthy_trace(), [call("generation")], TraceMeta())
    blob = json.dumps([s.as_dict() for s in d.stages]) + json.dumps(d.summary) + json.dumps(d.calls)
    for forbidden in ("SECRET PROMPT", "SECRET ANSWER", "answer text that must never be stored", "what is x"):
        assert forbidden not in blob
    assert "c1" not in json.dumps([s.detail for s in d.stages])        # no chunk ids either


def test_error_labels_are_sanitised_to_short_codes():
    tr = healthy_trace()
    tr.spans["generation"].data = {"error": "Bearer sk-abc123 failed\n at /secret/path\twith 'quotes' and  > markup <"}
    reason = by_stage(derive(tr, [], TraceMeta()))["generation"].fallback_reason
    assert len(reason) <= 120 and "\n" not in reason and "<" not in reason and "'" not in reason


# ─── LangGraph naming ─────────────────────────────────────────────────────────────────────────────────────

def test_langgraph_suffixes_map_to_the_same_stage_and_their_durations_add_up():
    assert base_span_name("rerank_attempt_2") == "rerank"
    assert base_span_name("claim_verification_repair_1") == "claim_verification"
    assert base_span_name("answer_repair_2") == "answer_repair"
    assert stage_for_span("citation_alignment") == "citation_validation"
    tr = healthy_trace()
    span(tr, "claim_extraction", 2.40, 2.50, claim_count=4)
    span(tr, "answer_repair_1", 3.10, 3.30)
    cv = by_stage(derive(tr, [], TraceMeta()))["claim_verification"]
    assert round(cv.duration_ms) == round(600 + 100 + 200)
    assert set(cv.sources) == {"claim_extraction", "claim_verification", "answer_repair_1"}


def test_citation_validation_is_reported_from_the_claim_pipeline_with_no_invented_duration():
    c = by_stage(derive(healthy_trace(), [], TraceMeta()))["citation_validation"]
    assert c.duration_ms is None and c.ts_basis == "derived" and c.output_count == 1


def test_summary_carries_cold_concurrency_and_worker_tags():
    s = derive(healthy_trace(), [], TraceMeta(tenant_id="ta", worker_id="w1", concurrency=3, cold=True)).summary
    assert (s["tenant_id"], s["worker_id"], s["concurrency"], s["cold"]) == ("ta", "w1", 3, True)
    assert s["versions"]["embedding_model"] == "bge-m3"


def test_every_timing_the_retrieval_service_reports_becomes_a_sub_stage_so_no_retrieval_time_is_unattributed():
    """`planned_fan_out` is the largest retrieval component on multi-sub-query questions (p50 ~2.1 s of a 2.8 s
    retrieval on the reference benchmark traces) and used to be dropped, along with dedup/hydrate."""
    tr = healthy_trace()
    tr.spans["retrieval"].data["timings_ms"].update({"dedup_diversity": 22.5, "hydrate": 14.2, "planned_fan_out": 2082.0,
                                                    "retrieval_total": 1579.0, "document_routing": 5.0})
    s = by_stage(derive(tr, [], TraceMeta()))
    assert s["retrieval_fan_out"].duration_ms == 2082.0 and s["retrieval_fan_out"].parent == "retrieval"
    assert s["retrieval_dedup"].duration_ms == 22.5 and s["retrieval_hydrate"].duration_ms == 14.2
    assert s["document_routing"].duration_ms == 5.0
    # `retrieval_total` is the service's own bookkeeping sum of the parts (double-counting parallel sources): never a stage
    assert not any("total" in name for name in s)
