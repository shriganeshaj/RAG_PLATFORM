"""
Telemetry tables.

Design constraints that shaped these:

  - Append-only and denormalized. Every row carries user_id/session_id/trace_id
    as plain columns rather than foreign keys. Telemetry must be writable even
    when the referenced row is gone (a deleted document, an anonymous caller),
    and a batched insert must never fail on a constraint check.

  - No payloads. There is no column for a prompt, a completion, a retrieved
    document or a request body (§1, §6, §8, §9). What Langfuse already stores in
    detail is referenced by trace_id, never copied.

  - Indexed for the dashboard's actual queries, not speculatively. Every index
    below backs a specific aggregate: the composite (timestamp, X) indexes exist
    because every analytics query is "filter a date window, then group by X",
    and a single-column timestamp index would leave the group-by unindexed.

All timestamps are UTC (see `utcnow`).
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.auth.models import utcnow
from app.db.sql import Base

# Bounded lengths so Postgres stores these inline rather than out-of-line.
_ID = String(64)
_ENDPOINT = String(255)


class TelemetryRequest(Base):
    """One row per HTTP request. The backbone of request analytics (§5) and
    endpoint performance (§6)."""

    __tablename__ = "telemetry_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(_ID, nullable=False, index=True)
    trace_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)
    user_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)

    endpoint: Mapped[str] = mapped_column(_ENDPOINT, nullable=False)
    method: Mapped[str] = mapped_column(String(10), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)

    environment: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    app_version: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    # §2: an active user performs a MEANINGFUL action; page loads don't count.
    # Materialized here so DAU/WAU/MAU is one indexed scan instead of a join
    # against the event table on every dashboard load.
    is_meaningful: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )

    __table_args__ = (
        # "requests over time", "latency over time" — the most common query.
        Index("ix_req_ts_status", "timestamp", "status_code"),
        # "requests by endpoint", "slowest endpoint", "endpoint error rate".
        Index("ix_req_endpoint_ts", "endpoint", "timestamp"),
        # "requests per user", "top users", per-user drill-down.
        Index("ix_req_user_ts", "user_id", "timestamp"),
        # DAU/WAU/MAU: distinct meaningful users in a window.
        Index("ix_req_meaningful_ts", "is_meaningful", "timestamp"),
        Index("ix_req_session_ts", "session_id", "timestamp"),
        # "which requests experienced high latency" (criterion 23).
        Index("ix_req_latency_ts", "latency_ms", "timestamp"),
    )


class TelemetryUsage(Base):
    """One row per LLM generation call: input/output token counts and the
    latency of that specific call (distinct from `TelemetryRequest.latency_ms`,
    which times the whole HTTP request). Backs the token-usage dashboard's
    daily/monthly rollups (§ usage dashboard).

    Token counts are ESTIMATES (`app.core.tokens.count_tokens`, cl100k_base)
    of the prompt actually sent and the answer actually returned — the same
    convention already used for context-budget estimation elsewhere in this
    codebase, with the same documented drift against the real server
    tokenizer. No provider in app.core.llm_providers surfaces a real `usage`
    field today; estimating here avoids changing the ChatProvider protocol's
    return shape to carry it through every call site for this one feature.

    `compression_ratio`/`tokens_saved` are nullable: populated only on the
    one call site where CompressionService's stats were already in scope,
    absent elsewhere — that is a "not measured here", not an error.
    """

    __tablename__ = "telemetry_usage"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)
    trace_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)
    user_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)

    model: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    compression_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    tokens_saved: Mapped[int | None] = mapped_column(Integer, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )

    __table_args__ = (
        # Daily/monthly token rollups, optionally filtered by model.
        Index("ix_usage_ts_model", "timestamp", "model"),
        # Top users by token consumption; per-user drill-down.
        Index("ix_usage_user_ts", "user_id", "timestamp"),
        # Drill-down from a usage row to its Langfuse trace.
        Index("ix_usage_trace", "trace_id"),
    )


class TelemetryEvent(Base):
    """One row per product event (§4). `event_data` holds only small, sanitized
    numeric/flag metadata — never prompts, answers or documents."""

    __tablename__ = "telemetry_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(_ID, nullable=False, index=True)
    request_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)
    trace_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)
    user_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)

    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    # Product feature this event counts towards (§11). Denormalized from
    # event_type so feature analytics is a GROUP BY rather than a CASE ladder
    # that has to be kept in sync with the enum.
    feature: Mapped[str | None] = mapped_column(String(48), nullable=True)
    # JSON text rather than a JSON column: portable across SQLite and Postgres,
    # and this field is only ever read back whole for drill-down, never queried
    # into.
    event_data: Mapped[str | None] = mapped_column(Text, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )

    __table_args__ = (
        Index("ix_evt_type_ts", "event_type", "timestamp"),
        Index("ix_evt_feature_ts", "feature", "timestamp"),
        Index("ix_evt_user_ts", "user_id", "timestamp"),
        # Feature adoption = distinct users per feature in a window.
        Index("ix_evt_feature_user", "feature", "user_id", "timestamp"),
        Index("ix_evt_session_ts", "session_id", "timestamp"),
    )


class TelemetryError(Base):
    """One row per error (§7). `sanitized_message` has passed through
    `events.sanitize_text`; there is deliberately no stack-trace column, because
    a trace is where a credential in a local variable would end up."""

    __tablename__ = "telemetry_errors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    error_id: Mapped[str] = mapped_column(_ID, nullable=False, index=True)
    request_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)
    trace_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)
    user_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)

    endpoint: Mapped[str] = mapped_column(_ENDPOINT, nullable=False, default="")
    # HTTP status or a domain code; kept short and low-cardinality.
    error_code: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # An ErrorCategory value.
    error_type: Mapped[str] = mapped_column(String(48), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="ERROR")
    sanitized_message: Mapped[str] = mapped_column(String(600), nullable=False, default="")
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )

    __table_args__ = (
        Index("ix_err_type_ts", "error_type", "timestamp"),
        Index("ix_err_endpoint_ts", "endpoint", "timestamp"),
        Index("ix_err_user_ts", "user_id", "timestamp"),
        # "top recurring errors" groups by (type, message).
        Index("ix_err_type_message", "error_type", "sanitized_message"),
    )


class TelemetrySession(Base):
    """One row per session (§3), mutated in place as the session progresses.

    The only non-append-only table here, because a session's duration and counts
    are only knowable as it accumulates. `session_id` is the primary key so the
    writer can upsert without a lookup.
    """

    __tablename__ = "telemetry_sessions"

    session_id: Mapped[str] = mapped_column(_ID, primary_key=True)
    user_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)

    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )
    # NULL while the session is still live; set when it goes idle past the
    # timeout, so "active sessions" is `ended_at IS NULL`.
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    duration_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    request_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chat_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_activity: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )

    __table_args__ = (
        Index("ix_ses_user_started", "user_id", "started_at"),
        # The idle-session reaper scans this.
        Index("ix_ses_open_activity", "ended_at", "last_activity"),
    )


class TelemetryFeedback(Base):
    """One row per feedback submission (§10).

    `trace_id` is what makes feedback actionable: a negative rating leads
    straight to the Langfuse trace of the answer that earned it.
    """

    __tablename__ = "telemetry_feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    feedback_id: Mapped[str] = mapped_column(_ID, nullable=False, index=True)
    request_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)
    trace_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)
    user_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(_ID, nullable=True, index=True)

    # -1 negative / +1 positive, or 1-5 when a scale is used. Stored as given;
    # `is_positive` is what the aggregates count, so the two never disagree.
    rating: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_positive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Free text from the user. Sanitized, bounded — it is the one field here that
    # can contain prose, and it is the user's own words, not model output.
    feedback: Mapped[str] = mapped_column(String(2000), nullable=False, default="")
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )

    __table_args__ = (
        Index("ix_fb_positive_ts", "is_positive", "timestamp"),
        Index("ix_fb_user_ts", "user_id", "timestamp"),
    )
