"""Turn a finished (or aborted) `Trace` plus the model calls it made into stage records.

This is a PURE function: no I/O, no clock, no global state. That is deliberate. It means

  * the same trace always yields the same records (deterministic diagnostics),
  * it is unit-testable with hand-built traces for every failure shape (missing telemetry, timed-out
    stage, cancelled request, fallback path), and
  * the three orchestrators (linear, streaming, LangGraph) need no per-stage call sites: whatever
    spans they already write are mapped here, so the paths cannot drift apart.

What it reads: `trace.spans[*].data` (counts, fallbacks, statuses the stages already record),
`RetrievalResult.timings_ms` inside the `retrieval` span, the model-call ledger records for the trace,
and `trace.versions`. What it never reads or stores: prompts, answers, retrieved passages, chunk ids.

Statuses (see `StageStatus`) are derived by explicit rules, listed in `span_status`, so "degraded" means
one thing everywhere instead of the four encodings the stages use today.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from app.diagnostics.stages import (
    FALLBACK_PREFIX_TO_STAGE, PURPOSE_TO_STAGE, REQUIRED_STAGES, RETRIEVAL_TIMING_TO_STAGE,
    STAGE_ORDER, StageRecord, StageStatus, base_span_name, stage_for_span,
)

#: A request cannot be called successful if one of these did not deliver.
CORE_STAGES = frozenset({"query_validation", "retrieval", "generation"})
#: Spans that are accounting about the request, not stages of it.
_NON_STAGE_SPANS = frozenset({"llm_calls"})
_TIMEOUT_MARKERS = ("timeout", "deadline")
_MAX_REASON = 120


@dataclass
class TraceMeta:
    """Facts about HOW the trace ended that the trace object itself does not hold."""

    terminal: str = "completed"       # completed | aborted | cancelled
    abort_reason: str = ""            # e.g. "TimeoutError" (exception class only, never a message)
    tenant_id: str = ""
    worker_id: str = ""
    concurrency: int = 1              # in-flight chat traces on this worker when this one started
    ordinal: int = 0                  # how many chat traces this worker had started before this one
    cold: bool = False


@dataclass
class DerivedTrace:
    summary: dict
    stages: list[StageRecord]
    calls: list[dict] = field(default_factory=list)


# --- small safe accessors -----------------------------------------------------------------------

def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")):   # NaN / inf are not measurements
        return None
    return float(value)


def _int(value: Any) -> Optional[int]:
    n = _num(value)
    return None if n is None else int(n)


def _str_list(value: Any) -> list[str]:
    """A list of strings from whatever the span held (a bare string or a non-list is not a list of codes)."""
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    return []


def _label(value: Any) -> str:
    """A short code, safe to store: letters, digits and a few separators only."""
    text = str(value or "")[:_MAX_REASON]
    return "".join(ch if (ch.isalnum() or ch in "_-.:, /") else "_" for ch in text).strip()


def _is_timeout(code: str) -> bool:
    low = code.lower()
    return any(m in low for m in _TIMEOUT_MARKERS)


# --- span -> (status, fields) ---------------------------------------------------------------------

@dataclass
class _SpanView:
    name: str
    stage: str
    start: float
    end: Optional[float]
    status: StageStatus
    reason: str = ""
    timed_out: bool = False
    cache: str = ""
    input_count: Optional[int] = None
    output_count: Optional[int] = None
    deadline_ms: Optional[float] = None
    queue_ms: Optional[float] = None
    model: str = ""
    config: str = ""
    detail: dict = field(default_factory=dict)

    @property
    def duration_ms(self) -> Optional[float]:
        if self.end is None or self.end < self.start:
            return None
        return (self.end - self.start) * 1000.0


def span_status(name: str, data: dict, ended: bool, cancelled_trace: bool) -> tuple[StageStatus, str, bool, dict]:
    """The rules, in priority order. Returns (status, fallback_reason, timed_out, detail).

    1. A span that never closed did not finish: `cancelled` if the request was stopped, else `failed`.
    2. An explicit `error` on the span means the stage did not deliver (`failed`). The LangGraph
       failure policy writes `error` + `skipped` for optional nodes whose failure the pipeline
       survived; that is still a failed STAGE (the request is what ends up degraded).
    3. Stage-specific signals the stage itself recorded: rerank `status`, retrieval `fallbacks`,
       evaluator `evaluation_status`, guardrail `action == error`, generation `cancelled`.
    Anything else that closed cleanly is `success`.
    """
    base = base_span_name(name)
    detail: dict = {}
    if not ended:
        if cancelled_trace:
            return StageStatus.CANCELLED, "request_cancelled", False, {"unclosed": True}
        return StageStatus.FAILED, "span_not_closed", False, {"unclosed": True}

    if data.get("error"):
        reason = _label(data.get("error"))
        detail["continued"] = bool(data.get("skipped"))
        return StageStatus.FAILED, reason or "error", _is_timeout(reason), detail
    if data.get("cancelled"):
        return StageStatus.CANCELLED, "request_cancelled", False, detail

    if base == "rerank":
        status = str(data.get("status") or "")
        fallbacks = _str_list(data.get("fallbacks"))
        detail["outcome"] = _label(data.get("outcome"))
        if status == "degraded" or fallbacks:
            reason = fallbacks[0] if fallbacks else (_label(data.get("error_category")) or "rerank_degraded")
            return StageStatus.DEGRADED, _label(reason), _is_timeout(reason) or detail["outcome"] == "timed_out", detail
        if status == "skipped":
            return StageStatus.SKIPPED, "", False, detail
        return StageStatus.SUCCESS, "", False, detail

    if base == "retrieval":
        fallbacks = _str_list(data.get("fallbacks"))
        if fallbacks:
            return StageStatus.DEGRADED, _label(",".join(fallbacks)), any(_is_timeout(f) for f in fallbacks), detail
        return StageStatus.SUCCESS, "", False, detail

    if base == "evaluation":
        metrics = data.get("metrics") if isinstance(data.get("metrics"), dict) else {}
        status = str(metrics.get("evaluation_status") or "ok")
        if status != "ok":
            reason = _label(metrics.get("evaluation_error")) or "evaluation_failed"
            detail["evaluation_status"] = _label(status)
            return StageStatus.FAILED, reason, _is_timeout(reason), detail
        return StageStatus.SUCCESS, "", False, detail

    if base in ("guardrail_input", "guardrail_output"):
        action = str(data.get("action") or "").lower()
        detail.update({"action": _label(action), "reason": _label(data.get("reason"))})
        if action == "error":
            return StageStatus.FAILED, _label(data.get("reason")) or "guardrail_error", False, detail
        # A policy decision (block / flag / redact) is the guardrail WORKING, not the stage failing.
        return StageStatus.SUCCESS, "", False, detail

    if base == "summary_route":
        return StageStatus.SUCCESS, "", False, detail

    return StageStatus.SUCCESS, "", False, detail


def _view(name: str, span: Any, versions: dict, cancelled_trace: bool) -> _SpanView:
    data = dict(span.data or {})
    ended = span.end_ts is not None
    status, reason, timed_out, detail = span_status(name, data, ended, cancelled_trace)
    base = base_span_name(name)
    v = _SpanView(
        name=name, stage=stage_for_span(name), start=float(span.start_ts),
        end=float(span.end_ts) if ended else None, status=status, reason=reason,
        timed_out=timed_out, detail=detail,
    )

    if base == "retrieval":
        counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}
        v.input_count = _int(data.get("top_k"))
        v.output_count = _int(data.get("chunk_count"))
        v.cache = "hit" if data.get("cache_hit") else "miss"
        v.config = _label(data.get("retrieval_version") or versions.get("retriever_version"))
        filters = data.get("filters") if isinstance(data.get("filters"), dict) else {}
        v.detail.update({
            "strategy": _label(data.get("strategy")),
            "fused": _int(counts.get("fused_count")),
            "final": _int(counts.get("final_count")),
            # A document / modality filter makes the vector query a filtered one, which is far slower on
            # Chroma than an unfiltered query (cost scales with the matched set), so it is tagged.
            "filtered": bool(filters.get("document_id") or filters.get("modalities")),
        })
    elif base == "rerank":
        v.input_count = _int(data.get("candidates_in"))
        v.output_count = _int(data.get("final_count")) if data.get("final_count") is not None else (
            len(data.get("post_order") or []) or None)
        v.deadline_ms = _num(data.get("deadline_ms")) or None
        v.queue_ms = _num(data.get("queue_wait_ms"))
        if data.get("cache_hit"):
            v.cache = "hit"
        elif (_int(data.get("scored")) or 0) > 0:
            v.cache = "miss"
        v.model = _label(data.get("backend"))
        v.config = _label(versions.get("reranker_version"))
        v.detail.update({"backend": _label(data.get("backend")), "batches": _int(data.get("batches")),
                         "scored": _int(data.get("scored"))})
    elif base == "candidate_filter":
        kept, removed = _int(data.get("kept")), _int(data.get("removed"))
        v.output_count = kept
        v.input_count = (kept or 0) + (removed or 0) if kept is not None else None
        v.detail.update({"removed": removed, "by_reason": data.get("by_reason") if isinstance(data.get("by_reason"), dict) else None})
    elif base == "evidence_assembly":
        v.output_count = _int(data.get("evidence_count"))
    elif base == "evidence_manifest":
        v.detail["nothing_supported"] = bool((data.get("counts") or {}).get("supported") == 0) if isinstance(data.get("counts"), dict) else None
    elif base == "generation":
        modalities = data.get("context_modalities")
        if isinstance(modalities, dict):
            v.input_count = int(sum(n for n in modalities.values() if isinstance(n, (int, float))))
        v.model = _label(versions.get("generator_model"))
        v.config = _label(versions.get("prompt_version"))
    elif base in ("claim_verification", "claim_extraction"):
        v.output_count = _int(data.get("claim_count"))
        v.detail.update({k: _int(data.get(k)) for k in (
            "supported", "unsupported", "contradicted", "repair_attempts", "invalid_citations_removed",
        ) if data.get(k) is not None})
        if data.get("verdict"):
            v.detail["verdict"] = _label(data.get("verdict"))
        v.config = _label(versions.get("prompt_version"))
    elif base == "evaluation":
        metrics = data.get("metrics") if isinstance(data.get("metrics"), dict) else {}
        v.detail["judge_sources"] = metrics.get("judge_sources") if isinstance(metrics.get("judge_sources"), dict) else None
        sources = (metrics.get("judge_sources") or {}) if isinstance(metrics.get("judge_sources"), dict) else {}
        if sources:
            hits = sum(1 for s in sources.values() if s == "cache")
            v.cache = "hit" if hits == len(sources) else ("miss" if hits == 0 else "partial")
    elif base == "guardrail_input":
        v.config = _label(data.get("policy_version"))
    elif base == "summary_route":
        v.detail["hit"] = bool(data.get("level") or data.get("hit"))
    return v


# --- ledger -> per-stage model-call facts ---------------------------------------------------------------

def _call_groups(calls: list[dict]) -> list[list[dict]]:
    """Group a stage's calls into sequential passes. Calls sharing a `request_id` ran as one logical
    pass (a rerank pass's batches, a verification round) and overlap in time; calls with no id are
    treated as sequential. Critical-path cost = sum over passes of the slowest call in the pass."""
    by_req: dict[str, list[dict]] = {}
    passes: list[list[dict]] = []
    for c in calls:
        rid = c.get("request_id") or ""
        if rid:
            if rid not in by_req:
                by_req[rid] = []
                passes.append(by_req[rid])
            by_req[rid].append(c)
        else:
            passes.append([c])
    return passes


def _critical_path(calls: list[dict], key: str) -> Optional[float]:
    if not calls:
        return None
    total = 0.0
    for group in _call_groups(calls):
        total += max((_num(c.get(key)) or 0.0) for c in group)
    return round(total, 2)


def _attach_calls(stage: StageRecord, calls: list[dict]) -> None:
    if not calls:
        return
    stage.model_calls = len(calls)
    stage.retries = sum(max(0, int(c.get("attempts") or 1) - 1) for c in calls)
    queue = _critical_path(calls, "queue_ms")
    retry = _critical_path(calls, "retry_ms")
    # The ledger's queue_ms includes retry back-off; split it out when the ledger recorded it.
    if queue is not None and retry:
        queue = max(0.0, queue - retry)
    stage.queue_ms = queue if stage.queue_ms is None else max(stage.queue_ms, queue or 0.0)
    stage.retry_ms = retry if retry is not None else None
    deadlines = [d for d in (_num(c.get("deadline_ms")) for c in calls) if d]
    if deadlines and stage.deadline_ms is None:
        stage.deadline_ms = max(deadlines)
    outcomes = [str(c.get("outcome") or "completed") for c in calls]
    if any(o == "timed_out" for o in outcomes):
        stage.timed_out = True
    models = sorted({str(c.get("model") or "") for c in calls if c.get("model")})
    if models and not stage.model:
        stage.model = models[0][:64]
    stage.detail["call_outcomes"] = {o: outcomes.count(o) for o in sorted(set(outcomes))}
    ttfts = [t for t in (_num(c.get("ttft_ms")) for c in calls) if t is not None]
    if ttfts and stage.stage == "generation":
        stage.detail["ttft_ms"] = round(max(ttfts), 1)
    tps = [t for t in (_num(c.get("tokens_per_second")) for c in calls) if t]
    if tps and stage.stage == "generation":
        stage.detail["tokens_per_second"] = round(sorted(tps)[len(tps) // 2], 1)
    completion = sum(int(c.get("completion_tokens") or 0) for c in calls)
    prompt = sum(int(c.get("prompt_tokens") or 0) for c in calls)
    if stage.stage == "generation":
        stage.detail["prompt_tokens"], stage.detail["completion_tokens"] = prompt, completion
        stage.output_count = stage.output_count if stage.output_count is not None else completion
    # A call that ended badly makes the stage at best degraded, even if the stage's own span closed cleanly.
    bad = [o for o in outcomes if o not in ("completed",)]
    if bad and stage.status in (StageStatus.SUCCESS,):
        stage.status = StageStatus.DEGRADED
        stage.fallback_reason = stage.fallback_reason or _label(bad[0])
    if stage.stage == "generation" and any(str(c.get("purpose")) == "generation_fallback" for c in calls):
        stage.status = StageStatus.DEGRADED if stage.status == StageStatus.SUCCESS else stage.status
        stage.fallback_reason = stage.fallback_reason or "generation_fallback"


# --- main entry ---------------------------------------------------------------------------------------

def derive(trace: Any, calls: list[dict], meta: Optional[TraceMeta] = None) -> DerivedTrace:
    """`trace` is an `app.models.schemas.Trace` (duck-typed: only spans/versions/answer fields are read)."""
    meta = meta or TraceMeta()
    versions = dict(getattr(trace, "versions", None) or {})
    spans = dict(getattr(trace, "spans", None) or {})
    cancelled_trace = meta.terminal == "cancelled" or any(
        bool((s.data or {}).get("cancelled")) for s in spans.values()
    )

    views = [
        _view(name, span, versions, cancelled_trace)
        for name, span in spans.items() if base_span_name(name) not in _NON_STAGE_SPANS
    ]

    by_stage: dict[str, list[_SpanView]] = {}
    for v in views:
        by_stage.setdefault(v.stage, []).append(v)

    calls_by_stage: dict[str, list[dict]] = {}
    for c in calls:
        stage = PURPOSE_TO_STAGE.get(str(c.get("purpose") or ""))
        if stage:
            calls_by_stage.setdefault(stage, []).append(c)

    records: dict[str, StageRecord] = {}
    for stage, group in by_stage.items():
        group.sort(key=lambda g: g.start)
        durations = [g.duration_ms for g in group if g.duration_ms is not None]
        rec = StageRecord(
            trace_id=trace.trace_id, stage=stage,
            status=max((g.status for g in group), key=lambda s: s.rank),
            start_ts=group[0].start,
            end_ts=None if any(g.end is None for g in group) else max(g.end for g in group if g.end is not None),
            duration_ms=round(sum(durations), 2) if durations else None,
            sources=[g.name for g in group],
        )
        worst = next((g for g in group if g.status == rec.status), group[0])
        rec.fallback_reason = worst.reason if rec.status != StageStatus.SUCCESS else ""
        rec.timed_out = any(g.timed_out for g in group)
        rec.input_count = next((g.input_count for g in group if g.input_count is not None), None)
        rec.output_count = next((g.output_count for g in reversed(group) if g.output_count is not None), None)
        rec.deadline_ms = next((g.deadline_ms for g in group if g.deadline_ms), None)
        rec.queue_ms = next((g.queue_ms for g in group if g.queue_ms is not None), None)
        rec.model = next((g.model for g in group if g.model), "")
        rec.config_version = next((g.config for g in group if g.config), "")
        caches = {g.cache for g in group if g.cache}
        rec.cache = caches.pop() if len(caches) == 1 else ("partial" if caches else "")
        for g in group:
            for k, val in g.detail.items():
                if val is not None:
                    rec.detail.setdefault(k, val)
        records[stage] = rec

    _expand_retrieval(trace, spans, records, versions, cancelled_trace)
    _apply_compression(trace.trace_id, spans, records, versions)
    _apply_citation(records, spans)

    for stage, rec in records.items():
        _attach_calls(rec, calls_by_stage.get(stage, []))
        if rec.duration_ms is not None:
            q = rec.queue_ms or 0.0
            rec.execution_ms = round(max(0.0, rec.duration_ms - min(q, rec.duration_ms)), 2)

    ordered = sorted(records.values(), key=lambda r: (STAGE_ORDER.get(r.stage, 999), r.stage))
    summary = _summarize(trace, ordered, calls, meta, cancelled_trace)
    return DerivedTrace(summary=summary, stages=ordered, calls=[_slim_call(c) for c in calls])


def _expand_retrieval(trace, spans, records, versions, cancelled_trace) -> None:
    """Break the `retrieval` span into its sub-stages using the durations/counts/fallbacks it recorded."""
    parent = records.get("retrieval")
    if parent is None:
        return
    rspan = next((s for n, s in spans.items() if base_span_name(n) == "retrieval"), None)
    data = dict(getattr(rspan, "data", None) or {})
    timings = data.get("timings_ms") if isinstance(data.get("timings_ms"), dict) else {}
    counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}
    fallbacks = _str_list(data.get("fallbacks"))
    cache_hit = bool(data.get("cache_hit"))

    count_map = {
        "dense_retrieval": ("vector_count",), "sparse_retrieval": ("bm25_count",),
        "exact_retrieval": ("exact_count",), "hybrid_fusion": ("fused_count",),
        "retrieval_expansion": ("expanded_count",),
    }
    fb_by_stage: dict[str, list[str]] = {}
    for code in fallbacks:
        prefix = code.split("_", 1)[0]
        stage = FALLBACK_PREFIX_TO_STAGE.get(prefix)
        if stage:
            fb_by_stage.setdefault(stage, []).append(code)

    # A sub-stage exists if it has a timing OR a fallback naming it (a source that timed out may
    # never have recorded a duration, but it certainly ran and did not deliver).
    wanted: dict[str, Optional[float]] = {}
    for key, stage in RETRIEVAL_TIMING_TO_STAGE.items():
        value = _num(timings.get(key))
        if value is not None:
            wanted[stage] = (wanted.get(stage) or 0.0) + value
    for stage in fb_by_stage:
        wanted.setdefault(stage, None)
    if counts.get("exact_count") is not None:
        wanted.setdefault("exact_retrieval", wanted.get("exact_retrieval"))

    for stage, duration in wanted.items():
        codes = fb_by_stage.get(stage, [])
        if codes:
            status, reason, timed_out = StageStatus.FAILED, _label(codes[0]), any(_is_timeout(c) for c in codes)
        else:
            status, reason, timed_out = (parent.status if parent.status == StageStatus.CANCELLED else StageStatus.SUCCESS), "", False
        out = None
        for ck in count_map.get(stage, ()):
            if counts.get(ck) is not None:
                out = _int(counts.get(ck))
        rec = StageRecord(
            trace_id=trace.trace_id, stage=stage, status=status, parent="retrieval",
            start_ts=parent.start_ts,
            end_ts=(parent.start_ts + duration / 1000.0) if (parent.start_ts is not None and duration is not None) else None,
            duration_ms=None if duration is None else round(duration, 2),
            ts_basis="approximate" if duration is not None else "duration_only",
            output_count=out, fallback_reason=reason, timed_out=timed_out,
            cache="hit" if (cache_hit and stage in ("embedding", "dense_retrieval", "sparse_retrieval")) else "",
            sources=[f"retrieval.timings_ms.{k}" for k, s in RETRIEVAL_TIMING_TO_STAGE.items() if s == stage and k in timings],
        )
        if stage == "embedding":
            rec.model = _label(versions.get("embedding_model"))
            rec.config_version = _label(data.get("embedding_version") or versions.get("embedding_version"))
        else:
            rec.config_version = _label(versions.get("retriever_version") or data.get("retrieval_version"))
        if stage in ("dense_retrieval", "sparse_retrieval", "exact_retrieval"):
            rec.input_count = _int(data.get("top_k"))
            rec.detail["index_version"] = _label(versions.get("index_version"))
            rec.detail["filtered"] = bool(parent.detail.get("filtered"))
        if cache_hit:
            rec.detail["note"] = "served from the retrieval cache; durations are those of the original run"
        records[stage] = rec

    # The parent's own status already reflects the fallbacks; a sub-stage failing under a degraded
    # parent is the explanation, not a second problem.


def _apply_compression(trace_id, spans, records, versions) -> None:
    gspan = next((s for n, s in spans.items() if base_span_name(n) == "generation"), None)
    if gspan is None:
        return
    data = gspan.data or {}
    comp = data.get("compression") if isinstance(data.get("compression"), dict) else None
    budget = data.get("token_budget") if isinstance(data.get("token_budget"), dict) else None
    if comp is None and budget is None:
        return
    gen = records.get("generation")
    status = StageStatus.SUCCESS
    reason = ""
    detail: dict = {}
    in_count = out_count = None
    duration = None
    if comp:
        in_count = _int(comp.get("items_in"))
        out_count = in_count
        duration = _num(comp.get("latency_ms"))
        detail.update({"provider": _label(comp.get("provider")), "tokens_before": _int(comp.get("tokens_before")),
                       "tokens_after": _int(comp.get("tokens_after")), "ratio": _num(comp.get("ratio"))})
        fb = _str_list(comp.get("fallbacks"))
        if fb:
            status, reason = StageStatus.DEGRADED, _label(fb[0])
    if budget:
        kept, total = _int(budget.get("blocks_kept")), _int(budget.get("blocks_in"))
        if total is not None:
            in_count, out_count = total, kept
        dropped = budget.get("dropped")
        n_dropped = len(dropped) if isinstance(dropped, (list, tuple)) else _int(dropped) or 0
        detail.update({"blocks_dropped": n_dropped, "levers": [_label(x) for x in (budget.get("levers") or [])][:6],
                       "over_budget": bool(budget.get("over_budget")),
                       "protected_dropped": len(budget.get("protected_dropped") or [])})
        # Dropping context to fit the window is the allocator doing its job; it becomes a degradation
        # only when it had to drop PROTECTED evidence or still could not fit.
        if budget.get("over_budget") or budget.get("protected_dropped"):
            status = StageStatus.DEGRADED
            reason = reason or ("protected_evidence_dropped" if budget.get("protected_dropped") else "over_budget")
    start = gen.start_ts if gen else None
    records["compression"] = StageRecord(
        trace_id=trace_id, stage="compression", status=status,
        parent="generation", start_ts=start,
        end_ts=(start + duration / 1000.0) if (start is not None and duration is not None) else None,
        duration_ms=None if duration is None else round(duration, 2),
        ts_basis="approximate" if duration is not None else "duration_only",
        input_count=in_count, output_count=out_count, fallback_reason=reason,
        config_version=_label(versions.get("compression_version")), detail={k: v for k, v in detail.items() if v is not None},
        sources=["generation.compression", "generation.token_budget"],
    )


def _apply_citation(records, spans) -> None:
    """Without a dedicated span, citation validation inside the claim pipeline is reported from what
    the pipeline recorded (`invalid_citations_removed`), with no duration rather than a guessed one."""
    if "citation_validation" in records:
        return
    cv = records.get("claim_verification")
    if cv is None:
        return
    removed = cv.detail.get("invalid_citations_removed")
    if removed is None:
        return
    records["citation_validation"] = StageRecord(
        trace_id=cv.trace_id, stage="citation_validation", status=StageStatus.SUCCESS,
        parent="claim_verification", ts_basis="derived", duration_ms=None,
        output_count=removed, detail={"invalid_citations_removed": removed,
                                      "note": "validated inside claim verification; no separate timing"},
        sources=["claim_verification.invalid_citations_removed"],
    )


def _slim_call(c: dict) -> dict:
    keep = ("purpose", "model", "stream", "started_at", "prompt_tokens", "completion_tokens", "queue_ms",
            "provider_ms", "retry_ms", "total_ms", "ttft_ms", "tokens_per_second", "attempts", "status",
            "error", "workload", "outcome", "deadline_ms", "overrun_ms", "hit_cap", "usage_source", "request_id")
    return {k: c.get(k) for k in keep}


def _summarize(trace, stages: list[StageRecord], calls: list[dict], meta: TraceMeta, cancelled: bool) -> dict:
    spans = dict(getattr(trace, "spans", None) or {})
    starts = [s.start_ts for s in spans.values() if s.start_ts]
    ends = [s.end_ts for s in spans.values() if s.end_ts]
    started = min(starts) if starts else float(getattr(trace, "created_at", 0.0) or 0.0)
    ended = max(ends) if ends else None
    pipeline_ms = round((ended - started) * 1000.0, 2) if (ended is not None and ended >= started) else None

    failed = [s for s in stages if s.status == StageStatus.FAILED and not s.parent]
    core_failed = [s for s in failed if s.stage in CORE_STAGES]
    degraded = [s.stage for s in stages if s.status == StageStatus.DEGRADED]
    failed_stage = (core_failed or failed or [None])[0]

    if meta.terminal == "aborted" or core_failed:
        status = "failed"
    elif cancelled:
        status = "cancelled"
    elif failed or degraded:
        status = "degraded"
    else:
        status = "success"

    names = {s.stage for s in stages}
    gi = next((s for s in stages if s.stage == "query_validation"), None)
    blocked = bool(getattr(trace, "blocked", None))
    if status == "failed":
        outcome = "failed"
    elif status == "cancelled":
        outcome = "cancelled"
    elif gi is not None and blocked and gi.detail.get("action") in ("block", "reject", "rejected"):
        outcome = "rejected_input"
    elif "summary_route" in names and "generation" not in names:
        outcome = "summary_routed"
    elif "generation" not in names:
        outcome = "abstained"
    elif blocked:
        outcome = "gated"
    else:
        outcome = "answered"

    fallbacks = sorted({s.fallback_reason for s in stages if s.fallback_reason and s.status != StageStatus.SUCCESS})
    ledger_calls = calls
    ev = next((s for s in stages if s.stage == "evaluation"), None)
    required_seen = sum(1 for k in REQUIRED_STAGES if k in names)
    versions = dict(getattr(trace, "versions", None) or {})
    return {
        "trace_id": trace.trace_id,
        "collection_id": getattr(trace, "collection_id", "") or "",
        "tenant_id": meta.tenant_id,
        "mode": getattr(getattr(trace, "mode", None), "value", str(getattr(trace, "mode", "")) or ""),
        "started_at": started,
        "ended_at": ended,
        "pipeline_ms": pipeline_ms,
        "status": status,
        "outcome": outcome,
        "failed_stage": failed_stage.stage if failed_stage else "",
        "degraded_stages": degraded,
        "fallbacks": fallbacks,
        "stages_observed": len(names),
        "required_observed": required_seen,
        "retry_count": int(getattr(trace, "retry_count", 0) or 0),
        "model_calls": len(ledger_calls),
        "retries": sum(max(0, int(c.get("attempts") or 1) - 1) for c in ledger_calls),
        "queue_ms": round(sum((_num(c.get("queue_ms")) or 0.0) for c in ledger_calls), 2),
        "provider_ms": round(sum((_num(c.get("provider_ms")) or 0.0) for c in ledger_calls), 2),
        "prompt_tokens": sum(int(c.get("prompt_tokens") or 0) for c in ledger_calls),
        "completion_tokens": sum(int(c.get("completion_tokens") or 0) for c in ledger_calls),
        "evaluation_status": (ev.detail.get("evaluation_status") or ("failed" if ev.status == StageStatus.FAILED else "ok")) if ev else "",
        "terminal": meta.terminal,
        "abort_reason": _label(meta.abort_reason),
        "worker_id": meta.worker_id,
        "concurrency": int(meta.concurrency),
        "cold": bool(meta.cold),
        "versions": {k: versions.get(k, "") for k in (
            "embedding_model", "embedding_version", "retriever_version", "reranker_version", "index_version",
            "prompt_version", "generator_model", "generation_config_version", "compression_version",
        ) if versions.get(k)},
    }
