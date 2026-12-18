"""Tenant-confined read models over the diagnostics tables.

Confinement is part of the query, never a filter on its result: every statement is built through
`_confine()`, which adds `tenant_id = :tenant` for a tenant-scoped caller and, when the caller can
read only some knowledge bases, `collection_id IN (...)`. An empty readable set matches nothing
(not everything). A platform caller (`Scope.tenant_id is None`) is unrestricted.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from sqlalchemy import false, func, select
from sqlalchemy.orm import Session

from app.diagnostics.config import get_diag_settings
from app.diagnostics.models import DiagModelCall, DiagStage, DiagTrace
from app.diagnostics.stages import REQUIRED_STAGES, STAGE_LABEL, STAGE_ORDER
from app.diagnostics.stats import rate, summary


@dataclass(frozen=True)
class Scope:
    #: None = platform (all tenants). Otherwise the one tenant this caller is confined to.
    tenant_id: Optional[str] = None
    #: None = every collection of the tenant; a list = only these (possibly empty = nothing).
    collection_ids: Optional[tuple[str, ...]] = None
    #: An explicit single-collection filter chosen by the caller (already authorised).
    collection_id: Optional[str] = None

    @property
    def is_platform(self) -> bool:
        return self.tenant_id is None

    @property
    def label(self) -> str:
        return "platform" if self.tenant_id is None else self.tenant_id


def _confine(stmt, model, scope: Scope):
    if scope.tenant_id is not None:
        stmt = stmt.where(model.tenant_id == scope.tenant_id)
    if scope.collection_ids is not None:
        # An empty readable set matches NOTHING (SQL false), never everything. Not a sentinel string: PostgreSQL
        # rejects NUL characters in literals.
        stmt = stmt.where(model.collection_id.in_(list(scope.collection_ids)) if scope.collection_ids else false())
    if scope.collection_id:
        stmt = stmt.where(model.collection_id == scope.collection_id)
    return stmt


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _loads(text: str, default):
    try:
        return json.loads(text) if text else default
    except (TypeError, ValueError):
        return default


# --- stage rows ---------------------------------------------------------------------------------------

_STAGE_COLS = (
    DiagStage.trace_id, DiagStage.stage, DiagStage.status, DiagStage.started_at, DiagStage.duration_ms,
    DiagStage.queue_ms, DiagStage.execution_ms, DiagStage.retry_ms, DiagStage.model_calls, DiagStage.retries,
    DiagStage.timed_out, DiagStage.cache, DiagStage.cold, DiagStage.concurrency, DiagStage.fallback_reason,
    DiagStage.input_count, DiagStage.output_count, DiagStage.parent, DiagStage.detail, DiagStage.ts_basis,
    DiagStage.collection_id, DiagStage.config_version, DiagStage.model,
)


def stage_rows(
    session: Session, scope: Scope, since: datetime, until: datetime, *,
    stages: Optional[Iterable[str]] = None, limit: Optional[int] = None,
) -> list[dict]:
    stmt = select(*_STAGE_COLS).where(DiagStage.started_at >= since, DiagStage.started_at <= until)
    stmt = _confine(stmt, DiagStage, scope)
    if stages:
        stmt = stmt.where(DiagStage.stage.in_(list(stages)))
    stmt = stmt.order_by(DiagStage.started_at.desc()).limit(limit or get_diag_settings().max_window_rows)
    return [dict(zip([c.key for c in _STAGE_COLS], row)) for row in session.execute(stmt).all()]


def trace_rows(session: Session, scope: Scope, since: datetime, until: datetime, limit: Optional[int] = None) -> list[DiagTrace]:
    stmt = select(DiagTrace).where(DiagTrace.started_at >= since, DiagTrace.started_at <= until)
    stmt = _confine(stmt, DiagTrace, scope).order_by(DiagTrace.started_at.desc())
    return list(session.scalars(stmt.limit(limit or get_diag_settings().max_window_rows)))


# --- stage latency / outcome read model -------------------------------------------------------------------

def stage_statistics(rows: list[dict]) -> dict[str, dict]:
    """Per-stage percentiles and outcome counts over already-fetched (and therefore already-confined) rows."""
    by_stage: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_stage[r["stage"]].append(r)
    out: dict[str, dict] = {}
    ordered = sorted(by_stage, key=lambda s: (STAGE_ORDER.get(s, 999), s))
    for stage in ordered:
        rs = by_stage[stage]
        statuses = Counter(r["status"] for r in rs)
        cache = Counter(r["cache"] for r in rs if r["cache"])
        cache_known = cache.get("hit", 0) + cache.get("miss", 0)
        out[stage] = {
            "stage": stage, "label": STAGE_LABEL.get(stage, stage),
            "required": stage in REQUIRED_STAGES,
            "parent": next((r["parent"] for r in rs if r["parent"]), ""),
            "n": len(rs),
            "status_counts": dict(statuses),
            "failure_rate": rate(statuses.get("failed", 0), len(rs)),
            "degraded_rate": rate(statuses.get("degraded", 0), len(rs)),
            "timeout_rate": rate(sum(1 for r in rs if r["timed_out"]), len(rs)),
            "cancelled_rate": rate(statuses.get("cancelled", 0), len(rs)),
            "duration_ms": summary(r["duration_ms"] for r in rs if r["duration_ms"] is not None),
            "queue_ms": summary(r["queue_ms"] for r in rs if r["queue_ms"] is not None),
            "execution_ms": summary(r["execution_ms"] for r in rs if r["execution_ms"] is not None),
            "retry_ms": summary(r["retry_ms"] for r in rs if r["retry_ms"]),
            "model_calls": sum(r["model_calls"] for r in rs),
            "retries": sum(r["retries"] for r in rs),
            "cache_hit_rate": rate(cache.get("hit", 0), cache_known),
            "cache_known": cache_known,
            "timestamps_approximate": any(r["ts_basis"] in ("approximate", "duration_only") for r in rs),
        }
    return out


def stage_split(rows: list[dict], stage: str) -> dict:
    """The same stage split by the conditions that explain latency: cold/warm, cache hit/miss,
    filtered/unfiltered vector query, and in-flight concurrency."""
    rs = [r for r in rows if r["stage"] == stage and r["duration_ms"] is not None]
    cfg = get_diag_settings()

    def dur(sel) -> dict:
        return summary(r["duration_ms"] for r in rs if sel(r))

    buckets = sorted(cfg.concurrency_buckets)

    def bucket(c: int) -> str:
        for b in buckets:
            if c <= b:
                return f"<={b}"
        return f">{buckets[-1]}"

    by_conc: dict[str, list[float]] = defaultdict(list)
    for r in rs:
        by_conc[bucket(int(r["concurrency"] or 1))].append(r["duration_ms"])
    filtered = [r for r in rs if _loads(r["detail"], {}).get("filtered") is True]
    unfiltered = [r for r in rs if _loads(r["detail"], {}).get("filtered") is False]
    return {
        "stage": stage,
        "cold": dur(lambda r: r["cold"]), "warm": dur(lambda r: not r["cold"]),
        "cache_hit": dur(lambda r: r["cache"] == "hit"), "cache_miss": dur(lambda r: r["cache"] == "miss"),
        "filtered": summary(r["duration_ms"] for r in filtered),
        "unfiltered": summary(r["duration_ms"] for r in unfiltered),
        "by_concurrency": {k: summary(v) for k, v in sorted(by_conc.items())},
    }


# --- health overview ----------------------------------------------------------------------------------------

def health_series(traces: list[DiagTrace], hours: int) -> dict:
    """Requests / degraded / failed / p95 pipeline time per bucket: hourly for windows up to 3 days, else daily."""
    hourly = hours <= 72
    fmt = "%Y-%m-%dT%H:00" if hourly else "%Y-%m-%d"
    buckets: dict[str, list[DiagTrace]] = defaultdict(list)
    for t in traces:
        if t.started_at is not None:
            buckets[_aware(t.started_at).strftime(fmt)].append(t)
    points = []
    for key in sorted(buckets):
        ts = buckets[key]
        points.append({
            "bucket": key, "requests": len(ts),
            "degraded": sum(1 for t in ts if t.status == "degraded"), "failed": sum(1 for t in ts if t.status == "failed"),
            "pipeline_p95_ms": summary(t.pipeline_ms for t in ts if t.pipeline_ms is not None)["p95"],
        })
    return {"granularity": "hour" if hourly else "day", "points": points}


def pipeline_health(traces: list[DiagTrace], stats: dict[str, dict], hours: Optional[int] = None) -> dict:
    n = len(traces)
    status = Counter(t.status for t in traces)
    outcome = Counter(t.outcome for t in traces)
    fallbacks: Counter = Counter()
    for t in traces:
        for code in _loads(t.fallbacks, []):
            fallbacks[code] += 1
    degraded_stage: Counter = Counter()
    for t in traces:
        for st in _loads(t.degraded_stages, []):
            degraded_stage[st] += 1
    failed_stage = Counter(t.failed_stage for t in traces if t.failed_stage)
    eval_traces = [t for t in traces if t.evaluation_status]
    pipeline = [t.pipeline_ms for t in traces if t.pipeline_ms is not None]
    request = [t.request_ms for t in traces if t.request_ms is not None]
    covered = [t for t in traces if t.stages_observed]
    return {
        "traces": n,
        "status_counts": dict(status),
        "outcome_counts": dict(outcome),
        "success_rate": rate(status.get("success", 0), n),
        "degraded_rate": rate(status.get("degraded", 0), n),
        "failure_rate": rate(status.get("failed", 0), n),
        "cancelled_rate": rate(status.get("cancelled", 0), n),
        "pipeline_ms": summary(pipeline),
        "request_ms": summary(request),
        "queue_ms": summary(t.queue_ms for t in traces if t.model_calls),
        "retried_traces": sum(1 for t in traces if t.retries),
        "evaluator_failure_rate": rate(sum(1 for t in eval_traces if t.evaluation_status == "failed"), len(eval_traces)),
        "evaluated": len(eval_traces),
        "top_fallbacks": [{"code": c, "count": k} for c, k in fallbacks.most_common(8)],
        "top_degraded_stages": [{"stage": c, "count": k} for c, k in degraded_stage.most_common(8)],
        "top_failed_stages": [{"stage": c, "count": k} for c, k in failed_stage.most_common(8)],
        "telemetry_coverage": {
            "traces_with_stages": len(covered),
            "avg_required_stages_observed": round(sum(t.required_observed for t in covered) / len(covered), 2) if covered else None,
            "required_stage_count": len(REQUIRED_STAGES),
        },
        "series": health_series(traces, hours) if hours else None,
        "stages": {k: {"n": v["n"], "p50": v["duration_ms"]["p50"], "p95": v["duration_ms"]["p95"],
                       "failure_rate": v["failure_rate"], "degraded_rate": v["degraded_rate"],
                       "timeout_rate": v["timeout_rate"]} for k, v in stats.items()},
    }


# --- model-call ledger read model ---------------------------------------------------------------------------

def model_call_stats(session: Session, scope: Scope, since: datetime, until: datetime) -> dict:
    cols = (DiagModelCall.purpose, DiagModelCall.model, DiagModelCall.total_ms, DiagModelCall.queue_ms,
            DiagModelCall.provider_ms, DiagModelCall.retry_ms, DiagModelCall.ttft_ms,
            DiagModelCall.tokens_per_second, DiagModelCall.prompt_tokens, DiagModelCall.completion_tokens,
            DiagModelCall.attempts, DiagModelCall.outcome, DiagModelCall.status, DiagModelCall.hit_cap,
            DiagModelCall.overrun_ms)
    stmt = select(*cols).where(DiagModelCall.started_at >= since, DiagModelCall.started_at <= until)
    stmt = _confine(stmt, DiagModelCall, scope).limit(get_diag_settings().max_window_rows)
    rows = [dict(zip([c.key for c in cols], r)) for r in session.execute(stmt).all()]
    by: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        by[(r["purpose"], r["model"])].append(r)
    groups = []
    for (purpose, model), rs in sorted(by.items()):
        outcomes = Counter(r["outcome"] for r in rs)
        groups.append({
            "purpose": purpose, "model": model, "calls": len(rs),
            "error_rate": rate(sum(1 for r in rs if r["status"] != "ok"), len(rs)),
            "timeout_rate": rate(outcomes.get("timed_out", 0), len(rs)),
            "outcomes": dict(outcomes),
            "retried": sum(1 for r in rs if (r["attempts"] or 1) > 1),
            "retries": sum(max(0, (r["attempts"] or 1) - 1) for r in rs),
            "hit_token_cap": sum(1 for r in rs if r["hit_cap"]),
            "total_ms": summary(r["total_ms"] for r in rs),
            "queue_ms": summary(r["queue_ms"] for r in rs),
            "provider_ms": summary(r["provider_ms"] for r in rs),
            "retry_ms": summary(r["retry_ms"] for r in rs if r["retry_ms"]),
            "ttft_ms": summary(r["ttft_ms"] for r in rs if r["ttft_ms"] is not None),
            "tokens_per_second": summary(r["tokens_per_second"] for r in rs if r["tokens_per_second"]),
            "prompt_tokens": sum(r["prompt_tokens"] for r in rs),
            "completion_tokens": sum(r["completion_tokens"] for r in rs),
            "overrun_ms_max": max((r["overrun_ms"] for r in rs), default=0.0),
        })
    return {
        "calls": len(rows),
        "prompt_tokens": sum(r["prompt_tokens"] for r in rows),
        "completion_tokens": sum(r["completion_tokens"] for r in rows),
        "groups": groups,
        "note": ("Token counts are estimates unless the provider reported usage; a cost figure is not "
                 "shown because no price table is configured for these models."),
    }


# --- traces list / detail ---------------------------------------------------------------------------------------

def list_traces(
    session: Session, scope: Scope, since: datetime, until: datetime, *,
    status: Optional[str] = None, stage: Optional[str] = None, outcome: Optional[str] = None,
    limit: int = 50, offset: int = 0,
) -> dict:
    stmt = select(DiagTrace).where(DiagTrace.started_at >= since, DiagTrace.started_at <= until)
    stmt = _confine(stmt, DiagTrace, scope)
    if status:
        stmt = stmt.where(DiagTrace.status == status)
    if outcome:
        stmt = stmt.where(DiagTrace.outcome == outcome)
    if stage:
        stmt = stmt.where(DiagTrace.trace_id.in_(
            _confine(select(DiagStage.trace_id).where(DiagStage.stage == stage, DiagStage.status.in_(("failed", "degraded", "cancelled"))), DiagStage, scope)
        ))
    total = session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = session.scalars(stmt.order_by(DiagTrace.started_at.desc()).limit(limit).offset(offset)).all()
    return {"total": total, "limit": limit, "offset": offset, "traces": [trace_summary(t) for t in rows]}


def trace_summary(t: DiagTrace) -> dict:
    return {
        "trace_id": t.trace_id, "collection_id": t.collection_id, "tenant_id": t.tenant_id, "mode": t.mode,
        "started_at": _aware(t.started_at).isoformat() if t.started_at else None,
        "status": t.status, "outcome": t.outcome, "failed_stage": t.failed_stage,
        "degraded_stages": _loads(t.degraded_stages, []), "fallbacks": _loads(t.fallbacks, []),
        "pipeline_ms": t.pipeline_ms, "request_ms": t.request_ms, "model_calls": t.model_calls,
        "retries": t.retries, "queue_ms": t.queue_ms, "provider_ms": t.provider_ms,
        "prompt_tokens": t.prompt_tokens, "completion_tokens": t.completion_tokens,
        "evaluation_status": t.evaluation_status, "terminal": t.terminal, "abort_reason": t.abort_reason,
        "worker_id": t.worker_id, "concurrency": t.concurrency, "cold": t.cold,
        "stages_observed": t.stages_observed, "required_observed": t.required_observed,
        "versions": _loads(t.versions, {}),
    }


def trace_detail(session: Session, scope: Scope, trace_id: str) -> Optional[dict]:
    """None when the trace does not exist OR is outside the caller's scope (indistinguishable on purpose)."""
    stmt = _confine(select(DiagTrace).where(DiagTrace.trace_id == trace_id), DiagTrace, scope)
    t = session.scalars(stmt).first()
    if t is None:
        return None
    srows = session.scalars(select(DiagStage).where(DiagStage.trace_id == trace_id)).all()
    calls = session.scalars(select(DiagModelCall).where(DiagModelCall.trace_id == trace_id).order_by(DiagModelCall.seq)).all()
    stages = []
    for s in sorted(srows, key=lambda r: (STAGE_ORDER.get(r.stage, 999), r.stage)):
        stages.append({
            "stage": s.stage, "label": STAGE_LABEL.get(s.stage, s.stage), "status": s.status, "parent": s.parent,
            "start_ts": s.start_ts, "end_ts": s.end_ts, "duration_ms": s.duration_ms, "ts_basis": s.ts_basis,
            "input_count": s.input_count, "output_count": s.output_count, "queue_ms": s.queue_ms,
            "execution_ms": s.execution_ms, "retry_ms": s.retry_ms, "model_calls": s.model_calls,
            "retries": s.retries, "timed_out": s.timed_out, "deadline_ms": s.deadline_ms,
            "fallback_reason": s.fallback_reason, "cache": s.cache, "model": s.model,
            "config_version": s.config_version, "detail": _loads(s.detail, {}), "sources": _loads(s.sources, []),
        })
    return {
        "trace": trace_summary(t), "stages": stages,
        "model_calls": [{
            "seq": c.seq, "purpose": c.purpose, "stage": c.stage, "model": c.model, "stream": c.stream,
            "total_ms": c.total_ms, "queue_ms": c.queue_ms, "retry_ms": c.retry_ms, "provider_ms": c.provider_ms,
            "ttft_ms": c.ttft_ms, "tokens_per_second": c.tokens_per_second, "prompt_tokens": c.prompt_tokens,
            "completion_tokens": c.completion_tokens, "attempts": c.attempts, "outcome": c.outcome,
            "status": c.status, "error": c.error, "deadline_ms": c.deadline_ms, "overrun_ms": c.overrun_ms,
            "hit_cap": c.hit_cap,
        } for c in calls],
    }
