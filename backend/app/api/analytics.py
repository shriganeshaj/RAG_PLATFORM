"""
Analytics dashboard API (§13).

Every endpoint takes the same filter set (start_date, end_date, and optionally
user_id / endpoint / event_type) through one shared dependency, so the dashboard
can apply a single date range to every card and chart (§15) without each
endpoint inventing its own parameter handling.

Aggregate endpoints are gated by `require_platform_admin`; the single-user endpoint by
`require_self_or_admin`, so a normal user can read their own analytics and
nobody else's.

Responses are plain dicts rather than Pydantic models. Their shape varies with
the filters (a chart's bucket granularity depends on the window), the dashboard
is the only consumer, and declaring ~40 nested response models would add
maintenance burden without adding a guarantee anyone checks.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.auth.deps import get_db, require_platform_admin, require_self_or_admin
from app.core.config import get_settings
from app.core.logger import get_logger
from app.telemetry import metrics
from app.telemetry.tracker import get_tracker

router = APIRouter(prefix="/api/analytics", tags=["analytics"])
logger = get_logger(__name__)


class DateRange:
    """Resolved, validated UTC window for a dashboard query."""

    def __init__(self, start: datetime, end: datetime):
        self.start = start
        self.end = end

    @property
    def days(self) -> float:
        return (self.end - self.start).total_seconds() / 86400.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "days": round(self.days, 2),
        }


def resolve_date_range(
    start_date: Optional[str] = None, end_date: Optional[str] = None
) -> DateRange:
    """Parse the shared date filter.

    A bare `YYYY-MM-DD` end date is widened to the END of that day, so
    "today → today" means the whole day rather than midnight-to-midnight (an
    empty window that looks like "no data").

    Kept as a plain function separate from the dependency below so the parsing
    rules can be tested directly — calling a FastAPI dependency outside a request
    hands you unresolved `Query` objects instead of values.
    """
    settings = get_settings()
    now = datetime.now(timezone.utc)

    end = _parse_boundary(end_date, end_of_day=True) if end_date else now
    start = _parse_boundary(start_date, end_of_day=False) if start_date else (end - timedelta(days=7))

    if start > end:
        raise HTTPException(status_code=400, detail="start_date must not be after end_date.")
    if (end - start).days > settings.analytics_max_range_days:
        # A guard, not a preference: without it one request could scan the whole
        # table and hold a connection open indefinitely.
        raise HTTPException(
            status_code=400,
            detail=f"Date range too large (max {settings.analytics_max_range_days} days).",
        )
    return DateRange(start, end)


def get_date_range(
    start_date: Optional[str] = Query(
        default=None, description="Inclusive start, YYYY-MM-DD or ISO-8601. Defaults to 7 days ago."
    ),
    end_date: Optional[str] = Query(
        default=None, description="Inclusive end, YYYY-MM-DD or ISO-8601. Defaults to now."
    ),
) -> DateRange:
    """FastAPI dependency wrapper — every analytics endpoint takes this, so one
    date range applies uniformly to every card and chart (§15)."""
    return resolve_date_range(start_date, end_date)


def _parse_boundary(value: str, end_of_day: bool) -> datetime:
    """Accept `YYYY-MM-DD` or a full ISO-8601 timestamp; always return UTC.

    Normalizing to UTC here is what keeps every downstream comparison correct:
    telemetry rows are written in UTC, and on SQLite the stored value carries no
    timezone to reconcile against.
    """
    text = value.strip()
    try:
        if len(text) == 10:
            day = date.fromisoformat(text)
            moment = time.max if end_of_day else time.min
            return datetime.combine(day, moment, tzinfo=timezone.utc)
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid date {value!r}. Use YYYY-MM-DD or an ISO-8601 timestamp.",
        ) from None


# ─── Endpoints ───────────────────────────────────────────────────────────────


@router.get("/overview")
def overview(
    window: DateRange = Depends(get_date_range),
    db: Session = Depends(get_db),
    _admin=Depends(require_platform_admin),
) -> dict[str, Any]:
    """Dashboard Section 1. Answers acceptance criteria 1-11, 14-16."""
    requests = metrics.request_totals(db, window.start, window.end)
    users = metrics.user_totals(db, window.start, window.end)
    sessions = metrics.session_totals(db, window.start, window.end)
    errors = metrics.error_totals(db, window.start, window.end)
    feedback = metrics.feedback_totals(db, window.start, window.end)

    return {
        "range": window.as_dict(),
        "users": users,
        "requests": requests,
        "sessions": sessions,
        "errors": {"total_errors": errors["total_errors"], "error_rate": errors["error_rate"]},
        "feedback": feedback,
        "charts": {
            "requests_over_time": metrics.requests_over_time(db, window.start, window.end),
            "active_users_over_time": metrics.active_users_over_time(db, window.start, window.end),
            "sessions_over_time": metrics.sessions_over_time(db, window.start, window.end),
            "errors_over_time": metrics.errors_over_time(db, window.start, window.end),
        },
    }


@router.get("/users")
def users_analytics(
    window: DateRange = Depends(get_date_range),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    _admin=Depends(require_platform_admin),
) -> dict[str, Any]:
    """Dashboard Section 2. Aggregate user analytics — admin only."""
    return {
        "range": window.as_dict(),
        "totals": metrics.user_totals(db, window.start, window.end),
        "activity_trend": metrics.active_users_over_time(db, window.start, window.end),
        "top_by_requests": metrics.top_users(db, window.start, window.end, order_by="requests"),
        "top_by_sessions": metrics.top_users(db, window.start, window.end, order_by="sessions"),
        "users": metrics.list_users(db, window.start, window.end, limit=limit, offset=offset),
    }


@router.get("/users/{user_id}")
def user_analytics(
    user_id: str,
    window: DateRange = Depends(get_date_range),
    db: Session = Depends(get_db),
    _authorized: str = Depends(require_self_or_admin),
) -> dict[str, Any]:
    """Per-user drill-down. A non-admin may only request their own user_id."""
    detail = metrics.user_detail(db, user_id, window.start, window.end)
    detail["range"] = window.as_dict()
    detail["recent_sessions"] = metrics.recent_sessions(
        db, window.start, window.end, limit=20, user_id=user_id
    )
    detail["recent_activity"] = metrics.recent_events(
        db, window.start, window.end, limit=50, user_id=user_id
    )
    return detail


@router.get("/requests")
def requests_analytics(
    window: DateRange = Depends(get_date_range),
    user_id: Optional[str] = Query(default=None),
    endpoint: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
    _admin=Depends(require_platform_admin),
) -> dict[str, Any]:
    """Dashboard Section 3. Answers criteria 7-11 and 23."""
    from app.telemetry.models import TelemetryRequest

    return {
        "range": window.as_dict(),
        "totals": metrics.request_totals(db, window.start, window.end, user_id, endpoint),
        "over_time": metrics.requests_over_time(db, window.start, window.end, user_id, endpoint),
        "by_endpoint": metrics.requests_by(
            db, window.start, window.end, TelemetryRequest.endpoint, user_id=user_id
        ),
        "by_status_code": metrics.requests_by(
            db, window.start, window.end, TelemetryRequest.status_code, user_id=user_id
        ),
        "by_method": metrics.requests_by(
            db, window.start, window.end, TelemetryRequest.method, user_id=user_id
        ),
        "slowest_requests": metrics.slowest_requests(db, window.start, window.end, limit=20),
    }


@router.get("/sessions")
def sessions_analytics(
    window: DateRange = Depends(get_date_range),
    user_id: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
    _admin=Depends(require_platform_admin),
) -> dict[str, Any]:
    """Criteria 14-16."""
    return {
        "range": window.as_dict(),
        "totals": metrics.session_totals(db, window.start, window.end, user_id),
        "over_time": metrics.sessions_over_time(db, window.start, window.end),
        "recent": metrics.recent_sessions(db, window.start, window.end, limit, user_id),
    }


@router.get("/features")
def features_analytics(
    window: DateRange = Depends(get_date_range),
    db: Session = Depends(get_db),
    _admin=Depends(require_platform_admin),
) -> dict[str, Any]:
    """Dashboard Section 4. Criterion 17."""
    return {
        "range": window.as_dict(),
        "features": metrics.feature_usage(db, window.start, window.end),
        "over_time": metrics.feature_usage_over_time(db, window.start, window.end),
    }


@router.get("/errors")
def errors_analytics(
    window: DateRange = Depends(get_date_range),
    error_type: Optional[str] = Query(default=None),
    endpoint: Optional[str] = Query(default=None),
    user_id: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
    _admin=Depends(require_platform_admin),
) -> dict[str, Any]:
    """Dashboard Section 6. Criteria 13, 19.

    `recent` carries request_id and trace_id, plus a Langfuse URL where one can
    be derived — the drill-down path the spec asks for.
    """
    recent = metrics.recent_errors(db, window.start, window.end, limit, error_type, endpoint)
    _attach_langfuse_links(recent)

    return {
        "range": window.as_dict(),
        "totals": metrics.error_totals(db, window.start, window.end, user_id, endpoint),
        "over_time": metrics.errors_over_time(db, window.start, window.end),
        "top_errors": metrics.top_errors(db, window.start, window.end),
        "recent": recent,
    }


@router.get("/feedback")
def feedback_analytics(
    window: DateRange = Depends(get_date_range),
    user_id: Optional[str] = Query(default=None),
    positive: Optional[bool] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
    _admin=Depends(require_platform_admin),
) -> dict[str, Any]:
    """Dashboard Section 7. Criterion 20."""
    recent = metrics.recent_feedback(db, window.start, window.end, limit, user_id, positive)
    _attach_langfuse_links(recent)

    return {
        "range": window.as_dict(),
        "totals": metrics.feedback_totals(db, window.start, window.end, user_id),
        "over_time": metrics.feedback_over_time(db, window.start, window.end),
        "recent": recent,
    }


@router.get("/endpoints")
def endpoints_analytics(
    window: DateRange = Depends(get_date_range),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _admin=Depends(require_platform_admin),
) -> dict[str, Any]:
    """Dashboard Section 3/5. Criteria 12-13: slowest endpoint, most errors."""
    performance = metrics.endpoint_performance(db, window.start, window.end, limit)
    slowest = sorted(
        (e for e in performance if e["p95_latency_ms"] is not None),
        key=lambda e: e["p95_latency_ms"], reverse=True,
    )
    most_errors = sorted(performance, key=lambda e: e["failure_count"], reverse=True)

    return {
        "range": window.as_dict(),
        "endpoints": performance,
        # Precomputed so the dashboard's headline answers don't depend on the
        # client sorting correctly.
        "slowest_endpoint": slowest[0] if slowest else None,
        "most_errors_endpoint": most_errors[0] if most_errors and most_errors[0]["failure_count"] else None,
    }


@router.get("/activity")
def activity_feed(
    window: DateRange = Depends(get_date_range),
    event_type: Optional[str] = Query(default=None),
    user_id: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    _admin=Depends(require_platform_admin),
) -> dict[str, Any]:
    """Recent event stream, plus event-type totals."""
    events = metrics.recent_events(db, window.start, window.end, limit, event_type, user_id)
    _attach_langfuse_links(events)
    return {
        "range": window.as_dict(),
        "totals": metrics.event_totals(db, window.start, window.end, event_type, user_id),
        "events": events,
    }


@router.get("/rag")
def rag_analytics(
    window: DateRange = Depends(get_date_range),
    db: Session = Depends(get_db),
    _admin=Depends(require_platform_admin),
) -> dict[str, Any]:
    """Aggregate RAG/LLM metrics (§8, §9). Criteria 21-22.

    Intentionally thin: Langfuse remains the source of truth for prompts,
    completions, retrieval spans and token detail.
    """
    return {"range": window.as_dict(), **metrics.rag_llm_totals(db, window.start, window.end)}


@router.get("/grounding")
def grounding_analytics(
    window: DateRange = Depends(get_date_range),
    db: Session = Depends(get_db),
    _admin=Depends(require_platform_admin),
) -> dict[str, Any]:
    """Claim-verification / grounded-synthesis dashboard metrics (Phase 2).

    Same shape and gating as /rag: aggregate-only, reads the `grounding`
    sub-object logged onto ANSWER_GENERATED payloads (see chat.py's
    _evaluate_decide_and_finalize), empty/zeroed fields when
    claim_verification_enabled has never been on for this window rather
    than an error — "no grounding data yet" is a valid dashboard state.
    """
    return {
        "range": window.as_dict(),
        **metrics.grounding_totals(db, window.start, window.end),
        "over_time": metrics.grounding_over_time(db, window.start, window.end),
    }


@router.get("/health")
def telemetry_health(
    db: Session = Depends(get_db),
    _admin=Depends(require_platform_admin),
) -> dict[str, Any]:
    """Dashboard Section 5 + self-observability.

    Telemetry that has silently stopped writing is worse than none, so the
    layer reports its own queue depth, drops and last error.
    """
    from datetime import timedelta as _td

    now = datetime.now(timezone.utc)
    hour_ago = now - _td(hours=1)

    tracker_stats = get_tracker().stats()
    recent = metrics.request_totals(db, hour_ago, now)

    return {
        "telemetry": tracker_stats,
        "last_hour": {
            "requests": recent["total_requests"],
            "error_rate": recent["error_rate"],
            "avg_latency_ms": recent["avg_latency_ms"],
            "p95_latency_ms": recent["p95_latency_ms"],
            "throughput_per_minute": recent["requests_per_minute"],
        },
        "rag": metrics.rag_llm_totals(db, hour_ago, now)["stage_latency"],
        # Infrastructure metrics (CPU/memory/GPU) are deliberately absent: this
        # deployment has no Prometheus, and §5 says not to duplicate
        # infrastructure monitoring. Point a Prometheus node/GPU exporter at the
        # host and surface it alongside this, rather than sampling it here.
        "infrastructure": None,
    }


def _attach_langfuse_links(rows: list[dict[str, Any]]) -> None:
    """Add `langfuse_url` to any row carrying a trace_id.

    This is what closes acceptance criterion 24: user → request → trace_id →
    Langfuse → detailed LLM/RAG execution. Resolved through
    ObservabilityService, so telemetry never imports Langfuse itself.
    """
    if not rows:
        return
    try:
        from app.services.observability.observability_service import get_observability_service

        observability = get_observability_service()
        cache: dict[str, Optional[str]] = {}
        for row in rows:
            trace_id = row.get("trace_id")
            if not trace_id:
                continue
            if trace_id not in cache:
                cache[trace_id] = observability.langfuse_trace_url(trace_id)
            row["langfuse_url"] = cache[trace_id]
    except Exception:  # noqa: BLE001 — a missing link must not fail the response
        logger.debug("Could not attach Langfuse links", exc_info=True)
