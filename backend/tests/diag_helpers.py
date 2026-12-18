"""Builders shared by the diagnostics tests: hand-made traces, ledger calls and stage rows.

Everything is synthetic and explicit - no model, no server - so each test states exactly the shape it
exercises (a timed-out stage, a cancelled request, a fallback path, ...).
"""
from __future__ import annotations

import json
import random
import time
from typing import Optional

from app.models.schemas import ExecutionMode, Trace, TraceSpan

T0 = 1_800_000_000.0


def span(trace: Trace, name: str, start: float, end: Optional[float], **data) -> None:
    trace.spans[name] = TraceSpan(name=name, start_ts=T0 + start, end_ts=None if end is None else T0 + end, data=data)


def healthy_trace(trace_id: str = "t_ok", collection_id: str = "coll_a", **overrides) -> Trace:
    tr = Trace(trace_id=trace_id, query="what is x", collection_id=collection_id, mode=ExecutionMode.SYNC,
               created_at=T0, answer="answer text that must never be stored", blocked=False,
               versions={"embedding_model": "bge-m3", "embedding_version": "e1", "retriever_version": "r1",
                         "reranker_version": "rr1", "index_version": "ix1", "prompt_version": "p1",
                         "generator_model": "gemma", "compression_version": "c1"})
    span(tr, "guardrail_input", 0.00, 0.01, action="allow", reason="ok", stage="input", policy_version="g1")
    span(tr, "query_classification", 0.01, 0.012, query_class="fact_lookup")
    span(tr, "retrieval", 0.012, 0.40, top_k=20, chunk_count=18, cache_hit=False, strategy="hybrid_rrf",
         timings_ms={"query_embedding": 90.0, "vector_search": 60.0, "bm25_search": 8.0, "fusion": 1.5, "expansion": 3.0},
         counts={"vector_count": 20, "bm25_count": 20, "fused_count": 25, "final_count": 18},
         fallbacks=[], filters={"collection_id": collection_id, "document_id": None, "modalities": None},
         prompt="SECRET PROMPT", chunk_ids=["c1", "c2"])
    span(tr, "rerank", 0.40, 0.90, status="ok", outcome="completed", fallbacks=[], candidates_in=18, scored=18,
         final_count=5, deadline_ms=3000, queue_wait_ms=20, backend="llm", cache_hit=False, pre_order=["c1"], post_order=["c1"])
    span(tr, "candidate_filter", 0.90, 0.91, kept=5, removed=1, by_reason={"duplicate": 1})
    span(tr, "evidence_assembly", 0.91, 0.92, evidence_count=5)
    span(tr, "generation", 0.92, 2.50, answer="SECRET ANSWER", prompt="SECRET PROMPT",
         context_modalities={"text": 5},
         token_budget={"blocks_in": 5, "blocks_kept": 5, "dropped": [], "levers": [], "protected_dropped": [], "over_budget": False},
         compression={"items_in": 5, "latency_ms": 10.0, "tokens_before": 900, "tokens_after": 800, "ratio": 0.11, "fallbacks": []})
    span(tr, "claim_verification", 2.50, 3.10, verified=True, claim_count=4, supported=4, unsupported=0, contradicted=0,
         repair_attempts=0, verdict="verified", invalid_citations_removed=1)
    span(tr, "guardrail_output", 3.10, 3.11, action="allow", reason="ok", stage="output")
    span(tr, "evaluation", 3.11, 4.00, metrics={"evaluation_status": "ok", "faithfulness": 0.9,
                                                   "judge_sources": {"faithfulness": "llm_judge"}})
    for k, v in overrides.items():
        setattr(tr, k, v)
    return tr


def call(purpose: str = "generation", **kw) -> dict:
    base = {"purpose": purpose, "model": "gemma", "stream": False, "started_at": T0, "prompt_tokens": 500,
            "completion_tokens": 100, "queue_ms": 5.0, "retry_ms": 0.0, "provider_ms": 900.0, "total_ms": 905.0,
            "ttft_ms": None, "tokens_per_second": None, "attempts": 1, "status": "ok", "error": "", "workload": "critical",
            "outcome": "completed", "deadline_ms": None, "overrun_ms": 0.0, "hit_cap": False, "usage_source": "estimated",
            "request_id": ""}
    base.update(kw)
    return base


def stage_row(stage: str, duration: float, *, status: str = "success", trace_id: Optional[str] = None, queue: Optional[float] = None,
              cache: str = "", cold: bool = False, concurrency: int = 1, timed_out: bool = False, detail: Optional[dict] = None,
              fallback: str = "", parent: str = "", ts_basis: str = "measured", i: int = 0) -> dict:
    return {
        "trace_id": trace_id or f"t{i}", "stage": stage, "status": status, "started_at": None, "duration_ms": duration,
        "queue_ms": queue, "execution_ms": None if duration is None else max(0.0, duration - (queue or 0.0)),
        "retry_ms": None, "model_calls": 0, "retries": 0, "timed_out": timed_out, "cache": cache, "cold": cold,
        "concurrency": concurrency, "fallback_reason": fallback, "input_count": None, "output_count": None,
        "parent": parent, "detail": json.dumps(detail or {}), "ts_basis": ts_basis, "collection_id": "coll_a",
        "config_version": "", "model": "",
    }


def latency_rows(stage: str, n: int, mean: float, spread: float, seed: int, **kw) -> list[dict]:
    """n rows with durations ~ lognormal around `mean` (heavy-tailed like real latency)."""
    rng = random.Random(seed)
    out = []
    for i in range(n):
        d = max(1.0, rng.lognormvariate(0, spread) * mean)
        out.append(stage_row(stage, d, i=i + seed * 100000, **kw))
    return out


class FakeDiagTrace:
    """Quacks like a DiagTrace row for analyzer tests."""

    def __init__(self, trace_id="x", outcome="answered", request_ms=None, pipeline_ms=None, status="success",
                 evaluation_status="", queue_ms=0.0, model_calls=0, retries=0):
        self.trace_id, self.outcome, self.request_ms, self.pipeline_ms = trace_id, outcome, request_ms, pipeline_ms
        self.status, self.evaluation_status, self.queue_ms = status, evaluation_status, queue_ms
        self.model_calls, self.retries = model_calls, retries
        self.fallbacks, self.degraded_stages, self.failed_stage = "[]", "[]", ""
        self.stages_observed = self.required_observed = 0


def health_of(traces: list, rows: list[dict]) -> dict:
    from app.diagnostics import queries

    return queries.pipeline_health(traces, queries.stage_statistics(rows))


def shift_trace(tr: Trace, seconds: float) -> Trace:
    """Move a whole trace in time (the fixtures are anchored at a fixed T0; API tests need 'now')."""
    tr.created_at += seconds
    for s in tr.spans.values():
        s.start_ts += seconds
        if s.end_ts is not None:
            s.end_ts += seconds
    return tr
