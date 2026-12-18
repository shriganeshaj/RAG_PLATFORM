"""Write side of the diagnostics store (called only from the telemetry writer thread).

Idempotent by construction: writing the same trace twice (a re-finalize after the background
evaluation, or two workers that both saw it) leaves exactly one row per (trace, stage), and a stage
written by a LATER writer replaces the earlier version of that stage. A late request-completion
stamp (the HTTP latency, which is known only when the response finishes, possibly before or after
the trace is finalised) is applied from whichever side arrives second.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.core.logger import get_logger
from app.diagnostics.models import DiagModelCall, DiagStage, DiagTrace
from app.diagnostics.stages import PURPOSE_TO_STAGE

logger = get_logger(__name__)


def _dt(epoch: Optional[float]) -> datetime:
    if epoch is None:
        return datetime.now(timezone.utc)
    return datetime.fromtimestamp(float(epoch), tz=timezone.utc)


def _json(value: Any) -> str:
    try:
        return json.dumps(value, default=str, separators=(",", ":"))[:4000]
    except (TypeError, ValueError):
        return "{}" if isinstance(value, dict) else "[]"


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def write_batch(session: Session, payloads: list[dict]) -> None:
    """One transaction per record, so a malformed record rolls back alone and the rest of the batch
    still lands (SAVEPOINTs are avoided: pysqlite's handling of them is unreliable)."""
    for payload in payloads:
        try:
            _write_one(session, payload)
            session.commit()
        except Exception:  # noqa: BLE001 — one bad record must not drop the rest of the batch
            session.rollback()
            logger.warning("Diagnostics record for %s could not be written.",
                           (payload.get("summary") or {}).get("trace_id"), exc_info=True)


def stamp_requests(session: Session, requests: list[dict]) -> None:
    """Apply request-completion stamps for requests that carry a trace id (request row written
    after the trace)."""
    for r in requests:
        trace_id = r.get("trace_id")
        if not trace_id:
            continue
        try:
            if stamp_request(session, trace_id, float(r["latency_ms"]), r["timestamp"]):
                session.commit()
        except Exception:  # noqa: BLE001
            session.rollback()
            logger.debug("Request stamp for %s failed", trace_id, exc_info=True)


def _write_one(session: Session, p: dict) -> None:
    s = p["summary"]
    trace_id = s["trace_id"]
    started = _dt(s.get("started_at"))
    row = session.get(DiagTrace, trace_id)
    values = dict(
        tenant_id=p.get("tenant_id", "") or "", collection_id=s.get("collection_id", "") or "",
        mode=s.get("mode", ""), started_at=started, pipeline_ms=s.get("pipeline_ms"),
        status=s["status"], outcome=s["outcome"], failed_stage=s.get("failed_stage", ""),
        degraded_stages=_json(s.get("degraded_stages") or []), fallbacks=_json(s.get("fallbacks") or []),
        stages_observed=int(s.get("stages_observed", 0)), required_observed=int(s.get("required_observed", 0)),
        retry_count=int(s.get("retry_count", 0)), model_calls=int(s.get("model_calls", 0)),
        retries=int(s.get("retries", 0)), queue_ms=float(s.get("queue_ms", 0.0)),
        provider_ms=float(s.get("provider_ms", 0.0)), prompt_tokens=int(s.get("prompt_tokens", 0)),
        completion_tokens=int(s.get("completion_tokens", 0)),
        evaluation_status=s.get("evaluation_status", ""), terminal=s.get("terminal", "completed"),
        abort_reason=s.get("abort_reason", ""), worker_id=s.get("worker_id", ""),
        concurrency=int(s.get("concurrency", 1)), cold=bool(s.get("cold", False)),
        versions=_json(s.get("versions") or {}), updated_at=datetime.now(timezone.utc),
    )
    if row is None:
        session.add(DiagTrace(trace_id=trace_id, **values))
    else:
        # A completed record is never downgraded to "aborted" by a stale second writer.
        if row.terminal == "completed" and values["terminal"] == "aborted":
            return
        for key, val in values.items():
            setattr(row, key, val)
    session.flush()

    stages = p.get("stages") or []
    if stages:
        names = [st["stage"] for st in stages]
        session.execute(delete(DiagStage).where(DiagStage.trace_id == trace_id, DiagStage.stage.in_(names)))
        for st in stages:
            session.add(_stage_row(st, p, s, started))

    calls = p.get("calls") or []
    if calls:
        session.execute(delete(DiagModelCall).where(DiagModelCall.trace_id == trace_id))
        for seq, c in enumerate(calls):
            session.add(DiagModelCall(
                trace_id=trace_id, tenant_id=p.get("tenant_id", "") or "",
                collection_id=s.get("collection_id", "") or "", started_at=_dt(c.get("started_at")),
                seq=seq, purpose=str(c.get("purpose") or "")[:32],
                stage=PURPOSE_TO_STAGE.get(str(c.get("purpose") or ""), ""),
                model=str(c.get("model") or "")[:64], stream=bool(c.get("stream")),
                prompt_tokens=int(c.get("prompt_tokens") or 0), completion_tokens=int(c.get("completion_tokens") or 0),
                queue_ms=float(c.get("queue_ms") or 0.0), provider_ms=float(c.get("provider_ms") or 0.0),
                retry_ms=c.get("retry_ms"), total_ms=float(c.get("total_ms") or 0.0), ttft_ms=c.get("ttft_ms"),
                tokens_per_second=c.get("tokens_per_second"), attempts=int(c.get("attempts") or 1),
                outcome=str(c.get("outcome") or "completed")[:24], status=str(c.get("status") or "ok")[:8],
                error=str(c.get("error") or "")[:64], workload=str(c.get("workload") or "")[:16],
                deadline_ms=c.get("deadline_ms"), overrun_ms=float(c.get("overrun_ms") or 0.0),
                hit_cap=bool(c.get("hit_cap")), usage_source=str(c.get("usage_source") or "estimated")[:12],
            ))
    session.flush()
    _apply_known_request(session, trace_id)


def _stage_row(st: dict, p: dict, s: dict, started: datetime) -> DiagStage:
    return DiagStage(
        trace_id=s["trace_id"], stage=st["stage"], tenant_id=p.get("tenant_id", "") or "",
        collection_id=s.get("collection_id", "") or "",
        started_at=_dt(st.get("start_ts")) if st.get("start_ts") else started,
        status=st["status"], start_ts=st.get("start_ts"), end_ts=st.get("end_ts"),
        duration_ms=st.get("duration_ms"), ts_basis=st.get("ts_basis", "measured"), parent=st.get("parent", ""),
        input_count=st.get("input_count"), output_count=st.get("output_count"),
        queue_ms=st.get("queue_ms"), execution_ms=st.get("execution_ms"), retry_ms=st.get("retry_ms"),
        model_calls=int(st.get("model_calls") or 0), retries=int(st.get("retries") or 0),
        timed_out=bool(st.get("timed_out")), deadline_ms=st.get("deadline_ms"),
        fallback_reason=str(st.get("fallback_reason") or "")[:120], cache=str(st.get("cache") or "")[:8],
        model=str(st.get("model") or "")[:64], config_version=str(st.get("config_version") or "")[:64],
        cold=bool(s.get("cold")), concurrency=int(s.get("concurrency", 1)),
        detail=_json(st.get("detail") or {}), sources=_json(st.get("sources") or []),
    )


# --- request-completion stamp -> request_ms + response_delivery -----------------------------------------

def _apply_known_request(session: Session, trace_id: str) -> None:
    """If the HTTP request row for this trace is already stored, stamp it (trace written second)."""
    from app.telemetry.models import TelemetryRequest

    req = session.execute(
        select(TelemetryRequest.latency_ms, TelemetryRequest.timestamp)
        .where(TelemetryRequest.trace_id == trace_id).order_by(TelemetryRequest.id.desc()).limit(1)
    ).first()
    if req is not None:
        stamp_request(session, trace_id, float(req[0]), _aware(req[1]))


def stamp_request(session: Session, trace_id: str, request_ms: float, request_end: datetime) -> bool:
    """Record the request's total latency on the trace and derive the `response_delivery` stage:
    the time from the last pipeline stage that finished inside the request to the request's end
    (serialisation, framework, send; the client's network is not visible from here).

    Stages that ended AFTER the request did (background evaluation in async mode) are ignored, so
    the tail of an async request is not mistaken for delivery time. Returns False when the trace
    is not stored (yet): the other side will apply the stamp when it arrives.
    """
    row = session.get(DiagTrace, trace_id)
    if row is None:
        return False
    row.request_ms = round(float(request_ms), 2)
    end_epoch = _aware(request_end).timestamp()
    ends = session.execute(
        select(func.max(DiagStage.end_ts)).where(
            DiagStage.trace_id == trace_id, DiagStage.parent == "", DiagStage.ts_basis == "measured",
            DiagStage.end_ts.is_not(None), DiagStage.end_ts <= end_epoch + 0.001,
        )
    ).scalar()
    session.execute(delete(DiagStage).where(DiagStage.trace_id == trace_id, DiagStage.stage == "response_delivery"))
    if ends is not None and end_epoch >= ends:
        duration = (end_epoch - float(ends)) * 1000.0
        session.add(DiagStage(
            trace_id=trace_id, stage="response_delivery", tenant_id=row.tenant_id, collection_id=row.collection_id,
            started_at=_dt(ends), status="success", start_ts=float(ends), end_ts=end_epoch,
            duration_ms=round(duration, 2), ts_basis="derived", cold=row.cold, concurrency=row.concurrency,
            execution_ms=round(duration, 2),
            detail=_json({"request_ms": round(float(request_ms), 2),
                          "note": "last stage end -> request end; excludes client network"}),
            sources=_json(["telemetry_requests.latency_ms"]),
        ))
    session.flush()
    return True


def purge_before(session: Session, cutoff: datetime) -> int:
    n = 0
    for model, column in ((DiagStage, DiagStage.started_at), (DiagModelCall, DiagModelCall.started_at),
                          (DiagTrace, DiagTrace.started_at)):
        n += session.execute(delete(model).where(column < cutoff)).rowcount or 0
    return n


def delete_for_collection(session: Session, collection_id: str) -> int:
    """Tenant data hygiene: when a collection is deleted its stage history goes with it."""
    n = 0
    for model in (DiagStage, DiagModelCall, DiagTrace):
        n += session.execute(delete(model).where(model.collection_id == collection_id)).rowcount or 0
    return n
