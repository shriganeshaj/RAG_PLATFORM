"""
Application telemetry and product analytics.

This layer sits ALONGSIDE Langfuse, not on top of it and not instead of it:

    Application telemetry (this package)   Langfuse (services/observability)
    ───────────────────────────────────    ─────────────────────────────────
    who used the product, how often,       what the model actually did:
    which features, how fast, what         prompts, completions, retrieval
    broke, what users thought              spans, token usage, scores
                            │
                            └── joined by trace_id ──┘

The division is strict. Nothing here stores a prompt, a completion, a retrieved
document or a generation span; those already exist in Langfuse in full detail and
duplicating them would double the storage cost while guaranteeing the two copies
eventually disagree. What this layer keeps is aggregate counters and the
`trace_id` needed to jump to the authoritative record.

Import surface — call sites should only ever need these:

    from app.telemetry import track_event, track_error, EventType, ErrorCategory

    track_event(EventType.CHAT_COMPLETED, {"latency_ms": 812})

Identity (user, session, request, trace) is picked up from the ambient request
context, so no call site threads it through. Every function here is failure-
isolated: telemetry cannot raise into application code.
"""
from __future__ import annotations

from typing import Any, Optional

from app.telemetry.context import (
    TelemetryContext,
    current,
    get_request_id,
    get_session_id,
    get_trace_id,
    get_user_id,
    set_trace_id,
    set_user_id,
)
from app.telemetry.events import (
    Feature,
    ErrorCategory,
    EventType,
    Severity,
)

__all__ = [
    "EventType",
    "ErrorCategory",
    "Severity",
    "Feature",
    "TelemetryContext",
    "current",
    "get_request_id",
    "get_session_id",
    "get_trace_id",
    "get_user_id",
    "set_trace_id",
    "set_user_id",
    "track_event",
    "track_error",
    "track_exception",
    "track_usage",
]


def track_event(
    event_type: EventType, data: Optional[dict[str, Any]] = None, **kwargs: Any
) -> None:
    """Record a product event. Never raises."""
    try:
        from app.telemetry.tracker import get_tracker

        get_tracker().track_event(event_type, data, **kwargs)
    except Exception:  # noqa: BLE001 — telemetry must never break a caller
        pass


def track_error(
    error_type: ErrorCategory, message: str, **kwargs: Any
) -> None:
    """Record a domain error. Never raises."""
    try:
        from app.telemetry.tracker import get_tracker

        get_tracker().track_error(error_type, message, **kwargs)
    except Exception:  # noqa: BLE001
        pass


def track_exception(exc: BaseException, **kwargs: Any) -> None:
    """Classify and record an exception. Never raises."""
    try:
        from app.telemetry.tracker import get_tracker

        get_tracker().track_exception(exc, **kwargs)
    except Exception:  # noqa: BLE001
        pass


def track_usage(**kwargs: Any) -> None:
    """Record one LLM generation call's token counts and latency. Never raises."""
    try:
        from app.telemetry.tracker import get_tracker

        get_tracker().track_usage(**kwargs)
    except Exception:  # noqa: BLE001
        pass
