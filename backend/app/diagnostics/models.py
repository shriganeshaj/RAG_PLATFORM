"""Diagnostics tables (same SQL database as telemetry, registered on the shared `Base`).

Shape decisions, all driven by multi-worker correctness and tenant isolation:

  * Everything is keyed by `trace_id`, which is minted once per request and is the same id the
    telemetry tables, the metadata-store trace and the Langfuse trace use. Any worker can write any
    part of a trace and the result converges: `DiagStage` is unique on (trace_id, stage), so a late
    write (an evaluation finished in a background task, or by another worker) REPLACES that stage
    instead of duplicating it.
  * `tenant_id` and `collection_id` are denormalised onto every row. Traces have no tenant column, so
    without this every read would need a join through the collection table to be confined; with it,
    confinement is a WHERE clause in the same query that reads the rows.
  * No payload columns: counts, durations, short codes and version strings only. There is nowhere to
    put a prompt, an answer or a passage.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.auth.models import utcnow
from app.db.sql import Base

_ID = String(64)


class DiagTrace(Base):
    """One row per traced request: the roll-up an operator filters on."""

    __tablename__ = "diag_traces"

    trace_id: Mapped[str] = mapped_column(_ID, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(_ID, nullable=False, default="", index=True)
    collection_id: Mapped[str] = mapped_column(_ID, nullable=False, default="", index=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="")

    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)
    pipeline_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    #: HTTP latency of the request that carried this trace. Known only when the response finishes, so
    #: it is stamped by whichever of {trace written, request row written} happens second.
    request_ms: Mapped[float | None] = mapped_column(Float, nullable=True)

    status: Mapped[str] = mapped_column(String(16), nullable=False, default="success", index=True)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False, default="")
    failed_stage: Mapped[str] = mapped_column(String(48), nullable=False, default="")
    degraded_stages: Mapped[str] = mapped_column(Text, nullable=False, default="[]")   # JSON list
    fallbacks: Mapped[str] = mapped_column(Text, nullable=False, default="[]")         # JSON list of short codes
    stages_observed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    required_observed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    model_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    retries: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    queue_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    provider_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    evaluation_status: Mapped[str] = mapped_column(String(16), nullable=False, default="")

    terminal: Mapped[str] = mapped_column(String(16), nullable=False, default="completed")
    abort_reason: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    worker_id: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    concurrency: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    cold: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    versions: Mapped[str] = mapped_column(Text, nullable=False, default="{}")          # JSON, short strings
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    __table_args__ = (
        Index("ix_dt_tenant_ts", "tenant_id", "started_at"),
        Index("ix_dt_coll_ts", "collection_id", "started_at"),
        Index("ix_dt_status_ts", "status", "started_at"),
    )


class DiagStage(Base):
    """One row per (trace, stage). Unique, so re-writing a stage replaces it."""

    __tablename__ = "diag_stages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trace_id: Mapped[str] = mapped_column(_ID, nullable=False, index=True)
    stage: Mapped[str] = mapped_column(String(48), nullable=False)
    tenant_id: Mapped[str] = mapped_column(_ID, nullable=False, default="")
    collection_id: Mapped[str] = mapped_column(_ID, nullable=False, default="")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    status: Mapped[str] = mapped_column(String(16), nullable=False, default="success")
    start_ts: Mapped[float | None] = mapped_column(Float, nullable=True)
    end_ts: Mapped[float | None] = mapped_column(Float, nullable=True)
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    ts_basis: Mapped[str] = mapped_column(String(16), nullable=False, default="measured")
    parent: Mapped[str] = mapped_column(String(48), nullable=False, default="")

    input_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    queue_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    execution_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    retry_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    model_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    retries: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    timed_out: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    deadline_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    fallback_reason: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    cache: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    model: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    config_version: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    cold: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    concurrency: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="{}")            # JSON, numbers/codes only
    sources: Mapped[str] = mapped_column(Text, nullable=False, default="[]")

    __table_args__ = (
        UniqueConstraint("trace_id", "stage", name="uq_diag_stage_trace_stage"),
        Index("ix_ds_stage_ts", "stage", "started_at"),
        Index("ix_ds_tenant_stage_ts", "tenant_id", "stage", "started_at"),
        Index("ix_ds_coll_ts", "collection_id", "started_at"),
        Index("ix_ds_status_ts", "status", "started_at"),
    )


class DiagModelCall(Base):
    """One persisted model call: the ledger's per-process records made durable and visible to every
    worker. (The in-memory ledger is still the live source; this is its history.)"""

    __tablename__ = "diag_model_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trace_id: Mapped[str] = mapped_column(_ID, nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(_ID, nullable=False, default="")
    collection_id: Mapped[str] = mapped_column(_ID, nullable=False, default="")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)   # order within the trace

    purpose: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    stage: Mapped[str] = mapped_column(String(48), nullable=False, default="")
    model: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    stream: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    queue_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    provider_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    retry_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    ttft_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    tokens_per_second: Mapped[float | None] = mapped_column(Float, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False, default="completed")
    status: Mapped[str] = mapped_column(String(8), nullable=False, default="ok")
    error: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    workload: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    deadline_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    overrun_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    hit_cap: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    usage_source: Mapped[str] = mapped_column(String(12), nullable=False, default="estimated")

    __table_args__ = (
        Index("ix_dmc_purpose_ts", "purpose", "started_at"),
        Index("ix_dmc_tenant_ts", "tenant_id", "started_at"),
    )


class DiagBaseline(Base):
    """A pinned reference (per-stage percentiles + rates) a window is compared against. One row is
    `active`; pinning a new one retires the previous (history is kept)."""

    __tablename__ = "diag_baselines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    scope: Mapped[str] = mapped_column(_ID, nullable=False, default="platform", index=True)   # "platform" | tenant id
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_by: Mapped[str] = mapped_column(_ID, nullable=False, default="")
    window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    payload: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class DiagAlert(Base):
    """Regression alerts, de-duplicated on `fingerprint` so a persisting condition is ONE row whose
    `last_seen`/`occurrences` advance, not a new row per evaluation."""

    __tablename__ = "diag_alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    fingerprint: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    scope: Mapped[str] = mapped_column(_ID, nullable=False, default="platform", index=True)
    rule: Mapped[str] = mapped_column(String(48), nullable=False, default="")
    severity: Mapped[str] = mapped_column(String(12), nullable=False, default="warning")
    stage: Mapped[str] = mapped_column(String(48), nullable=False, default="")
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    payload: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)
    occurrences: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
