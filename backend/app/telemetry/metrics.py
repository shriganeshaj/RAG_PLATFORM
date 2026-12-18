"""
Analytics aggregation.

Every function here answers one dashboard question with SQL that runs entirely in
the database (§13, §17): GROUP BY, COUNT, AVG and ordered LIMITs against the
indexes declared in models.py. Nothing loads a result set into Python to reduce
it — the only rows returned are the aggregate rows the dashboard displays.

Two portability problems are solved once, here, so no caller has to care which
database it is talking to:

  _bucket_expr  time bucketing        strftime (SQLite) / to_char (Postgres)
  percentiles   P50/P95/P99           ordered OFFSET (SQLite) /
                                      percentile_cont (Postgres)

Percentiles are the interesting one. SQLite has no percentile function, so the
naive fix is to pull every latency into Python — which is exactly what §17
forbids. The offset approach keeps the work in the database: count the rows, then
fetch the single row at the requested rank using the (latency_ms, timestamp)
index.

All timestamps are UTC. Callers pass UTC boundaries; `analytics.py` normalizes
them before they get here.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Sequence

from sqlalchemy import and_, case, distinct, func, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.auth.models import User
from app.telemetry.events import EventType, Feature
from app.telemetry.models import (
    TelemetryError,
    TelemetryEvent,
    TelemetryFeedback,
    TelemetryRequest,
    TelemetrySession,
    TelemetryUsage,
)

# ─── Dialect helpers ─────────────────────────────────────────────────────────


def _dialect(session: Session) -> str:
    try:
        return session.get_bind().dialect.name
    except Exception:  # pragma: no cover - defensive
        return "sqlite"


def _bucket_expr(session: Session, column, granularity: str = "day"):
    """A time-bucket label ("2026-08-17", "2026-08", or "2026-08-17T14:00")
    computed in SQL."""
    if _dialect(session) == "postgresql":
        fmt = {"hour": 'YYYY-MM-DD"T"HH24:00', "month": "YYYY-MM"}.get(granularity, "YYYY-MM-DD")
        return func.to_char(column, fmt)
    fmt = {"hour": "%Y-%m-%dT%H:00", "month": "%Y-%m"}.get(granularity, "%Y-%m-%d")
    return func.strftime(fmt, column)


def percentiles(
    session: Session, column: ColumnElement, where: Sequence,
    ps: tuple[float, ...] = (0.5, 0.95, 0.99),
) -> dict[str, Optional[float]]:
    """P50/P95/P99 of `column`, computed database-side.

    Returns {"p50": x, "p95": y, "p99": z}; values are None when the window has
    no rows (an honest "no data", not a misleading 0).
    """
    labels = [f"p{int(p * 100)}" for p in ps]
    empty: dict[str, Optional[float]] = {label: None for label in labels}

    if _dialect(session) == "postgresql":
        cols = [
            func.percentile_cont(p).within_group(column.asc()).label(label)
            for p, label in zip(ps, labels)
        ]
        row = session.execute(select(*cols).where(and_(*where))).one_or_none()
        if row is None:
            return empty
        return {
            label: (round(float(value), 2) if value is not None else None)
            for label, value in zip(labels, row)
        }

    # SQLite: rank-by-offset. One COUNT plus one indexed single-row read per
    # percentile — still entirely in the database.
    total = int(
        session.scalar(select(func.count()).select_from(column.table).where(and_(*where))) or 0
    )
    if total == 0:
        return empty

    out: dict[str, Optional[float]] = {}
    for p, label in zip(ps, labels):
        offset = min(total - 1, max(0, int(round(p * (total - 1)))))
        value = session.scalar(
            select(column).where(and_(*where)).order_by(column.asc()).limit(1).offset(offset)
        )
        out[label] = round(float(value), 2) if value is not None else None
    return out


def _rate(numerator: int, denominator: int) -> float:
    """Percentage, guarded against an empty window."""
    if not denominator:
        return 0.0
    return round(100.0 * numerator / denominator, 2)


def _window(start: datetime, end: datetime, column):
    return [column >= start, column <= end]


def _granularity_for(start: datetime, end: datetime) -> str:
    """Hourly buckets for short windows, daily beyond ~2 days.

    A 90-day range bucketed hourly would return 2160 points — more than a chart
    can render and more than the browser should receive.
    """
    return "hour" if (end - start) <= timedelta(days=2) else "day"


# ─── Requests (§5) ───────────────────────────────────────────────────────────


def request_totals(
    session: Session, start: datetime, end: datetime,
    user_id: Optional[str] = None, endpoint: Optional[str] = None,
) -> dict[str, Any]:
    where = _window(start, end, TelemetryRequest.timestamp)
    if user_id:
        where.append(TelemetryRequest.user_id == user_id)
    if endpoint:
        where.append(TelemetryRequest.endpoint == endpoint)

    # One pass for the counts and the mean; conditional SUMs avoid three separate
    # scans of the same window.
    row = session.execute(
        select(
            func.count().label("total"),
            func.sum(case((TelemetryRequest.status_code < 400, 1), else_=0)).label("ok"),
            func.sum(case((TelemetryRequest.status_code >= 400, 1), else_=0)).label("failed"),
            func.avg(TelemetryRequest.latency_ms).label("avg_latency"),
            func.max(TelemetryRequest.latency_ms).label("max_latency"),
            func.count(distinct(TelemetryRequest.user_id)).label("unique_users"),
            func.count(distinct(TelemetryRequest.session_id)).label("unique_sessions"),
        ).where(and_(*where))
    ).one()

    total = int(row.total or 0)
    successful = int(row.ok or 0)
    failed = int(row.failed or 0)
    pcts = percentiles(session, TelemetryRequest.latency_ms, where)

    minutes = max(1.0, (end - start).total_seconds() / 60.0)
    hours = max(1.0, minutes / 60.0)
    days = max(1.0, hours / 24.0)

    return {
        "total_requests": total,
        "successful_requests": successful,
        "failed_requests": failed,
        "success_rate": _rate(successful, total),
        "error_rate": _rate(failed, total),
        "avg_latency_ms": round(float(row.avg_latency), 2) if row.avg_latency is not None else None,
        "max_latency_ms": round(float(row.max_latency), 2) if row.max_latency is not None else None,
        "p50_latency_ms": pcts["p50"],
        "p95_latency_ms": pcts["p95"],
        "p99_latency_ms": pcts["p99"],
        "requests_per_minute": round(total / minutes, 2),
        "requests_per_hour": round(total / hours, 2),
        "requests_per_day": round(total / days, 2),
        "unique_users": int(row.unique_users or 0),
        "unique_sessions": int(row.unique_sessions or 0),
    }


def requests_over_time(
    session: Session, start: datetime, end: datetime,
    user_id: Optional[str] = None, endpoint: Optional[str] = None,
) -> list[dict[str, Any]]:
    where = _window(start, end, TelemetryRequest.timestamp)
    if user_id:
        where.append(TelemetryRequest.user_id == user_id)
    if endpoint:
        where.append(TelemetryRequest.endpoint == endpoint)

    bucket = _bucket_expr(session, TelemetryRequest.timestamp, _granularity_for(start, end))
    rows = session.execute(
        select(
            bucket.label("bucket"),
            func.count().label("total"),
            func.sum(case((TelemetryRequest.status_code >= 400, 1), else_=0)).label("errors"),
            func.avg(TelemetryRequest.latency_ms).label("avg_latency"),
        )
        .where(and_(*where))
        .group_by(bucket)
        .order_by(bucket)
    ).all()

    return [
        {
            "bucket": r.bucket,
            "requests": int(r.total or 0),
            "errors": int(r.errors or 0),
            "avg_latency_ms": round(float(r.avg_latency), 2) if r.avg_latency is not None else None,
        }
        for r in rows
    ]


def requests_by(
    session: Session, start: datetime, end: datetime, column, limit: int = 25,
    user_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Group requests by any single column (endpoint, method, status_code)."""
    where = _window(start, end, TelemetryRequest.timestamp)
    if user_id:
        where.append(TelemetryRequest.user_id == user_id)

    rows = session.execute(
        select(column.label("key"), func.count().label("total"))
        .where(and_(*where))
        .group_by(column)
        .order_by(func.count().desc())
        .limit(limit)
    ).all()
    return [{"key": str(r.key), "count": int(r.total or 0)} for r in rows]


# ─── Endpoint performance (§6) ───────────────────────────────────────────────


def endpoint_performance(
    session: Session, start: datetime, end: datetime, limit: int = 50,
) -> list[dict[str, Any]]:
    """Per-endpoint counts, error rate and latency.

    The percentile columns are computed per endpoint, so this is one grouped
    query plus a bounded number of small ranked reads. `limit` is what keeps that
    bounded — hence the explicit cap rather than "all endpoints".
    """
    where = _window(start, end, TelemetryRequest.timestamp)
    rows = session.execute(
        select(
            TelemetryRequest.endpoint.label("endpoint"),
            func.count().label("total"),
            func.sum(case((TelemetryRequest.status_code < 400, 1), else_=0)).label("ok"),
            func.sum(case((TelemetryRequest.status_code >= 400, 1), else_=0)).label("failed"),
            func.avg(TelemetryRequest.latency_ms).label("avg_latency"),
            func.max(TelemetryRequest.latency_ms).label("max_latency"),
        )
        .where(and_(*where))
        .group_by(TelemetryRequest.endpoint)
        .order_by(func.count().desc())
        .limit(limit)
    ).all()

    out: list[dict[str, Any]] = []
    for r in rows:
        endpoint_where = where + [TelemetryRequest.endpoint == r.endpoint]
        pcts = percentiles(session, TelemetryRequest.latency_ms, endpoint_where)
        total = int(r.total or 0)
        out.append({
            "endpoint": r.endpoint,
            "request_count": total,
            "success_count": int(r.ok or 0),
            "failure_count": int(r.failed or 0),
            "error_rate": _rate(int(r.failed or 0), total),
            "avg_latency_ms": round(float(r.avg_latency), 2) if r.avg_latency is not None else None,
            "max_latency_ms": round(float(r.max_latency), 2) if r.max_latency is not None else None,
            "p50_latency_ms": pcts["p50"],
            "p95_latency_ms": pcts["p95"],
            "p99_latency_ms": pcts["p99"],
        })
    return out


def slowest_requests(
    session: Session, start: datetime, end: datetime, limit: int = 20,
    min_latency_ms: float = 0.0,
) -> list[dict[str, Any]]:
    """Individual slow requests (criterion 23), with the ids needed to trace
    them onward into Langfuse."""
    where = _window(start, end, TelemetryRequest.timestamp)
    if min_latency_ms:
        where.append(TelemetryRequest.latency_ms >= min_latency_ms)

    rows = session.execute(
        select(
            TelemetryRequest.request_id, TelemetryRequest.trace_id,
            TelemetryRequest.user_id, TelemetryRequest.endpoint,
            TelemetryRequest.method, TelemetryRequest.status_code,
            TelemetryRequest.latency_ms, TelemetryRequest.timestamp,
        )
        .where(and_(*where))
        .order_by(TelemetryRequest.latency_ms.desc())
        .limit(limit)
    ).all()

    return [
        {
            "request_id": r.request_id, "trace_id": r.trace_id, "user_id": r.user_id,
            "endpoint": r.endpoint, "method": r.method, "status_code": r.status_code,
            "latency_ms": round(float(r.latency_ms), 2),
            "timestamp": _iso(r.timestamp),
        }
        for r in rows
    ]


# ─── Users (§2) ──────────────────────────────────────────────────────────────


def _active_users_between(session: Session, start: datetime, end: datetime) -> int:
    """Distinct users with at least one MEANINGFUL request in the window.

    `is_meaningful` is what implements the spec's definition: a page load is not
    activity. Anonymous traffic has user_id NULL and is excluded by COUNT
    DISTINCT, which is correct — an unattributed request is not a known user.
    """
    return int(session.scalar(
        select(func.count(distinct(TelemetryRequest.user_id))).where(
            TelemetryRequest.timestamp >= start,
            TelemetryRequest.timestamp <= end,
            TelemetryRequest.is_meaningful.is_(True),
            TelemetryRequest.user_id.is_not(None),
        )
    ) or 0)


def user_totals(
    session: Session, start: datetime, end: datetime, now: Optional[datetime] = None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    total_users = int(session.scalar(select(func.count(User.id))) or 0)

    # DAU/WAU/MAU are defined relative to NOW, not to the selected window — "how
    # many users are active today" must not change because the filter says
    # last 90 days.
    dau = _active_users_between(session, now - timedelta(days=1), now)
    wau = _active_users_between(session, now - timedelta(days=7), now)
    mau = _active_users_between(session, now - timedelta(days=30), now)

    active_in_range = _active_users_between(session, start, end)

    new_users = int(session.scalar(
        select(func.count(User.id)).where(User.created_at >= start, User.created_at <= end)
    ) or 0)

    # Returning = active in the window but registered before it. Complements
    # new_users without double counting.
    returning = int(session.scalar(
        select(func.count(distinct(TelemetryRequest.user_id)))
        .select_from(TelemetryRequest)
        .join(User, User.user_id == TelemetryRequest.user_id)
        .where(
            TelemetryRequest.timestamp >= start,
            TelemetryRequest.timestamp <= end,
            TelemetryRequest.is_meaningful.is_(True),
            User.created_at < start,
        )
    ) or 0)

    return {
        "total_users": total_users,
        "active_users": active_in_range,
        "dau": dau,
        "wau": wau,
        "mau": mau,
        "new_users": new_users,
        "returning_users": returning,
        "inactive_users": max(0, total_users - active_in_range),
    }


def active_users_over_time(
    session: Session, start: datetime, end: datetime,
) -> list[dict[str, Any]]:
    bucket = _bucket_expr(session, TelemetryRequest.timestamp, _granularity_for(start, end))
    rows = session.execute(
        select(bucket.label("bucket"), func.count(distinct(TelemetryRequest.user_id)).label("users"))
        .where(
            TelemetryRequest.timestamp >= start,
            TelemetryRequest.timestamp <= end,
            TelemetryRequest.is_meaningful.is_(True),
            TelemetryRequest.user_id.is_not(None),
        )
        .group_by(bucket)
        .order_by(bucket)
    ).all()
    return [{"bucket": r.bucket, "active_users": int(r.users or 0)} for r in rows]


def top_users(
    session: Session, start: datetime, end: datetime, limit: int = 10,
    order_by: str = "requests",
) -> list[dict[str, Any]]:
    """Top users by request count or by session count (§14 Section 2)."""
    request_count = func.count(TelemetryRequest.id).label("request_count")
    session_count = func.count(distinct(TelemetryRequest.session_id)).label("session_count")
    order = session_count if order_by == "sessions" else request_count

    rows = session.execute(
        select(
            TelemetryRequest.user_id,
            request_count,
            session_count,
            func.avg(TelemetryRequest.latency_ms).label("avg_latency"),
            func.sum(case((TelemetryRequest.status_code >= 400, 1), else_=0)).label("errors"),
            User.email, User.display_name, User.last_active_at,
        )
        .select_from(TelemetryRequest)
        .outerjoin(User, User.user_id == TelemetryRequest.user_id)
        .where(
            TelemetryRequest.timestamp >= start,
            TelemetryRequest.timestamp <= end,
            TelemetryRequest.user_id.is_not(None),
        )
        .group_by(TelemetryRequest.user_id, User.email, User.display_name, User.last_active_at)
        .order_by(order.desc())
        .limit(limit)
    ).all()

    return [
        {
            "user_id": r.user_id,
            "email": r.email,
            "display_name": r.display_name,
            "request_count": int(r.request_count or 0),
            "session_count": int(r.session_count or 0),
            "avg_latency_ms": round(float(r.avg_latency), 2) if r.avg_latency is not None else None,
            "error_count": int(r.errors or 0),
            "last_active_at": _iso(r.last_active_at),
        }
        for r in rows
    ]


def user_detail(
    session: Session, user_id: str, start: datetime, end: datetime,
) -> dict[str, Any]:
    """Per-user drill-down (§14 Section 2)."""
    user = session.scalar(select(User).where(User.user_id == user_id))

    totals = request_totals(session, start, end, user_id=user_id)

    session_count = int(session.scalar(
        select(func.count(TelemetrySession.session_id)).where(
            TelemetrySession.user_id == user_id,
            TelemetrySession.started_at >= start,
            TelemetrySession.started_at <= end,
        )
    ) or 0)

    # Event counts per type, so chats / documents / feedback all come from one
    # grouped query instead of one query each.
    event_rows = session.execute(
        select(TelemetryEvent.event_type, func.count().label("total"))
        .where(
            TelemetryEvent.user_id == user_id,
            TelemetryEvent.timestamp >= start,
            TelemetryEvent.timestamp <= end,
        )
        .group_by(TelemetryEvent.event_type)
    ).all()
    events = {r.event_type: int(r.total or 0) for r in event_rows}

    feature_rows = session.execute(
        select(TelemetryEvent.feature, func.count().label("total"))
        .where(
            TelemetryEvent.user_id == user_id,
            TelemetryEvent.feature.is_not(None),
            TelemetryEvent.timestamp >= start,
            TelemetryEvent.timestamp <= end,
        )
        .group_by(TelemetryEvent.feature)
        .order_by(func.count().desc())
    ).all()

    error_count = int(session.scalar(
        select(func.count(TelemetryError.id)).where(
            TelemetryError.user_id == user_id,
            TelemetryError.timestamp >= start,
            TelemetryError.timestamp <= end,
        )
    ) or 0)

    feedback_row = session.execute(
        select(
            func.count().label("total"),
            func.sum(case((TelemetryFeedback.is_positive.is_(True), 1), else_=0)).label("positive"),
        ).where(
            TelemetryFeedback.user_id == user_id,
            TelemetryFeedback.timestamp >= start,
            TelemetryFeedback.timestamp <= end,
        )
    ).one()

    return {
        "user_id": user_id,
        "email": user.email if user else None,
        "display_name": user.display_name if user else None,
        "is_admin": bool(user.is_admin) if user else False,
        "created_at": _iso(user.created_at) if user else None,
        "last_active_at": _iso(user.last_active_at) if user else None,
        "requests": totals,
        "session_count": session_count,
        "chat_count": events.get(EventType.CHAT_COMPLETED.value, 0),
        "document_upload_count": events.get(EventType.DOCUMENT_UPLOADED.value, 0),
        "document_delete_count": events.get(EventType.DOCUMENT_DELETED.value, 0),
        "search_count": events.get(EventType.SEARCH_PERFORMED.value, 0),
        "error_count": error_count,
        "feedback_count": int(feedback_row.total or 0),
        "positive_feedback_count": int(feedback_row.positive or 0),
        "events_by_type": events,
        "features": [
            {"feature": r.feature, "count": int(r.total or 0)} for r in feature_rows
        ],
        "requests_over_time": requests_over_time(session, start, end, user_id=user_id),
    }


def list_users(
    session: Session, start: datetime, end: datetime, limit: int = 100, offset: int = 0,
) -> list[dict[str, Any]]:
    """Registered users with their activity in the window."""
    rows = session.execute(
        select(
            User.user_id, User.email, User.display_name, User.is_admin,
            User.created_at, User.last_active_at,
            func.count(TelemetryRequest.id).label("request_count"),
            func.count(distinct(TelemetryRequest.session_id)).label("session_count"),
        )
        .outerjoin(
            TelemetryRequest,
            and_(
                TelemetryRequest.user_id == User.user_id,
                TelemetryRequest.timestamp >= start,
                TelemetryRequest.timestamp <= end,
            ),
        )
        .group_by(
            User.user_id, User.email, User.display_name, User.is_admin,
            User.created_at, User.last_active_at,
        )
        .order_by(func.count(TelemetryRequest.id).desc(), User.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    return [
        {
            "user_id": r.user_id, "email": r.email, "display_name": r.display_name,
            "is_admin": bool(r.is_admin), "created_at": _iso(r.created_at),
            "last_active_at": _iso(r.last_active_at),
            "request_count": int(r.request_count or 0),
            "session_count": int(r.session_count or 0),
        }
        for r in rows
    ]


# ─── Sessions (§3) ───────────────────────────────────────────────────────────


def session_totals(
    session: Session, start: datetime, end: datetime, user_id: Optional[str] = None,
) -> dict[str, Any]:
    where = _window(start, end, TelemetrySession.started_at)
    if user_id:
        where.append(TelemetrySession.user_id == user_id)

    row = session.execute(
        select(
            func.count().label("total"),
            func.sum(case((TelemetrySession.ended_at.is_(None), 1), else_=0)).label("active"),
            func.avg(TelemetrySession.duration_seconds).label("avg_duration"),
            func.avg(TelemetrySession.request_count).label("avg_requests"),
            func.avg(TelemetrySession.chat_count).label("avg_chats"),
            func.sum(TelemetrySession.chat_count).label("total_chats"),
            func.max(TelemetrySession.duration_seconds).label("max_duration"),
        ).where(and_(*where))
    ).one()

    return {
        "total_sessions": int(row.total or 0),
        "active_sessions": int(row.active or 0),
        "avg_session_duration_seconds": round(float(row.avg_duration), 1) if row.avg_duration is not None else 0.0,
        "avg_requests_per_session": round(float(row.avg_requests), 2) if row.avg_requests is not None else 0.0,
        "avg_chats_per_session": round(float(row.avg_chats), 2) if row.avg_chats is not None else 0.0,
        "total_chats": int(row.total_chats or 0),
        "max_session_duration_seconds": round(float(row.max_duration), 1) if row.max_duration is not None else 0.0,
    }


def sessions_over_time(
    session: Session, start: datetime, end: datetime,
) -> list[dict[str, Any]]:
    bucket = _bucket_expr(session, TelemetrySession.started_at, _granularity_for(start, end))
    rows = session.execute(
        select(
            bucket.label("bucket"),
            func.count().label("total"),
            func.avg(TelemetrySession.duration_seconds).label("avg_duration"),
        )
        .where(TelemetrySession.started_at >= start, TelemetrySession.started_at <= end)
        .group_by(bucket)
        .order_by(bucket)
    ).all()
    return [
        {
            "bucket": r.bucket, "sessions": int(r.total or 0),
            "avg_duration_seconds": round(float(r.avg_duration), 1) if r.avg_duration is not None else 0.0,
        }
        for r in rows
    ]


def recent_sessions(
    session: Session, start: datetime, end: datetime, limit: int = 50,
    user_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    where = _window(start, end, TelemetrySession.started_at)
    if user_id:
        where.append(TelemetrySession.user_id == user_id)
    rows = session.execute(
        select(TelemetrySession)
        .where(and_(*where))
        .order_by(TelemetrySession.started_at.desc())
        .limit(limit)
    ).scalars().all()

    return [
        {
            "session_id": r.session_id, "user_id": r.user_id,
            "started_at": _iso(r.started_at), "ended_at": _iso(r.ended_at),
            "duration_seconds": round(float(r.duration_seconds), 1),
            "request_count": r.request_count, "chat_count": r.chat_count,
            "last_activity": _iso(r.last_activity),
            "is_active": r.ended_at is None,
        }
        for r in rows
    ]


# ─── Events & features (§4, §11) ─────────────────────────────────────────────


def event_totals(
    session: Session, start: datetime, end: datetime,
    event_type: Optional[str] = None, user_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    where = _window(start, end, TelemetryEvent.timestamp)
    if event_type:
        where.append(TelemetryEvent.event_type == event_type)
    if user_id:
        where.append(TelemetryEvent.user_id == user_id)

    rows = session.execute(
        select(
            TelemetryEvent.event_type,
            func.count().label("total"),
            func.count(distinct(TelemetryEvent.user_id)).label("unique_users"),
        )
        .where(and_(*where))
        .group_by(TelemetryEvent.event_type)
        .order_by(func.count().desc())
    ).all()
    return [
        {
            "event_type": r.event_type, "count": int(r.total or 0),
            "unique_users": int(r.unique_users or 0),
        }
        for r in rows
    ]


def feature_usage(
    session: Session, start: datetime, end: datetime,
) -> list[dict[str, Any]]:
    """Per-feature usage, unique users and adoption (§11).

    Adoption is unique users of the feature over total registered users — the
    denominator is deliberately all users, not just active ones, so adoption
    answers "how much of the user base has taken this up".
    """
    total_users = int(session.scalar(select(func.count(User.id))) or 0)

    rows = session.execute(
        select(
            TelemetryEvent.feature,
            func.count().label("total"),
            func.count(distinct(TelemetryEvent.user_id)).label("unique_users"),
        )
        .where(
            TelemetryEvent.timestamp >= start,
            TelemetryEvent.timestamp <= end,
            TelemetryEvent.feature.is_not(None),
        )
        .group_by(TelemetryEvent.feature)
        .order_by(func.count().desc())
    ).all()

    seen = {r.feature for r in rows}
    out = [
        {
            "feature": r.feature,
            "usage_count": int(r.total or 0),
            "unique_users": int(r.unique_users or 0),
            "adoption_percent": _rate(int(r.unique_users or 0), total_users),
        }
        for r in rows
    ]
    # Include zero-usage features so the dashboard shows what exists but is
    # unused — an empty row is a finding, a missing row looks like an oversight.
    for feature in Feature:
        if feature.value not in seen:
            out.append({
                "feature": feature.value, "usage_count": 0,
                "unique_users": 0, "adoption_percent": 0.0,
            })
    return out


def feature_usage_over_time(
    session: Session, start: datetime, end: datetime,
) -> list[dict[str, Any]]:
    bucket = _bucket_expr(session, TelemetryEvent.timestamp, _granularity_for(start, end))
    rows = session.execute(
        select(bucket.label("bucket"), TelemetryEvent.feature, func.count().label("total"))
        .where(
            TelemetryEvent.timestamp >= start,
            TelemetryEvent.timestamp <= end,
            TelemetryEvent.feature.is_not(None),
        )
        .group_by(bucket, TelemetryEvent.feature)
        .order_by(bucket)
    ).all()
    return [
        {"bucket": r.bucket, "feature": r.feature, "count": int(r.total or 0)}
        for r in rows
    ]


def recent_events(
    session: Session, start: datetime, end: datetime, limit: int = 100,
    event_type: Optional[str] = None, user_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Activity feed (§13 /activity)."""
    where = _window(start, end, TelemetryEvent.timestamp)
    if event_type:
        where.append(TelemetryEvent.event_type == event_type)
    if user_id:
        where.append(TelemetryEvent.user_id == user_id)

    rows = session.execute(
        select(TelemetryEvent)
        .where(and_(*where))
        .order_by(TelemetryEvent.timestamp.desc(), TelemetryEvent.id.desc())
        .limit(limit)
    ).scalars().all()

    return [
        {
            "event_id": r.event_id, "event_type": r.event_type, "feature": r.feature,
            "user_id": r.user_id, "session_id": r.session_id,
            "request_id": r.request_id, "trace_id": r.trace_id,
            "event_data": r.event_data, "timestamp": _iso(r.timestamp),
        }
        for r in rows
    ]


# ─── Errors (§7) ─────────────────────────────────────────────────────────────


def error_totals(
    session: Session, start: datetime, end: datetime,
    user_id: Optional[str] = None, endpoint: Optional[str] = None,
) -> dict[str, Any]:
    where = _window(start, end, TelemetryError.timestamp)
    if user_id:
        where.append(TelemetryError.user_id == user_id)
    if endpoint:
        where.append(TelemetryError.endpoint == endpoint)

    total = int(session.scalar(select(func.count(TelemetryError.id)).where(and_(*where))) or 0)
    request_count = int(session.scalar(
        select(func.count(TelemetryRequest.id)).where(
            TelemetryRequest.timestamp >= start, TelemetryRequest.timestamp <= end
        )
    ) or 0)

    by_type = session.execute(
        select(TelemetryError.error_type, func.count().label("total"))
        .where(and_(*where)).group_by(TelemetryError.error_type)
        .order_by(func.count().desc())
    ).all()

    by_endpoint = session.execute(
        select(TelemetryError.endpoint, func.count().label("total"))
        .where(and_(*where)).group_by(TelemetryError.endpoint)
        .order_by(func.count().desc()).limit(20)
    ).all()

    by_severity = session.execute(
        select(TelemetryError.severity, func.count().label("total"))
        .where(and_(*where)).group_by(TelemetryError.severity)
        .order_by(func.count().desc())
    ).all()

    return {
        "total_errors": total,
        # Errors as a share of traffic, which is what makes the number
        # interpretable — 500 errors means nothing without the request count.
        "error_rate": _rate(total, request_count),
        "by_type": [{"key": r.error_type, "count": int(r.total or 0)} for r in by_type],
        "by_endpoint": [{"key": r.endpoint, "count": int(r.total or 0)} for r in by_endpoint],
        "by_severity": [{"key": r.severity, "count": int(r.total or 0)} for r in by_severity],
    }


def errors_over_time(
    session: Session, start: datetime, end: datetime,
) -> list[dict[str, Any]]:
    bucket = _bucket_expr(session, TelemetryError.timestamp, _granularity_for(start, end))
    rows = session.execute(
        select(bucket.label("bucket"), func.count().label("total"))
        .where(TelemetryError.timestamp >= start, TelemetryError.timestamp <= end)
        .group_by(bucket).order_by(bucket)
    ).all()
    return [{"bucket": r.bucket, "errors": int(r.total or 0)} for r in rows]


def top_errors(
    session: Session, start: datetime, end: datetime, limit: int = 20,
) -> list[dict[str, Any]]:
    """Most frequent (type, message) pairs — "what is actually breaking"."""
    rows = session.execute(
        select(
            TelemetryError.error_type,
            TelemetryError.sanitized_message,
            func.count().label("total"),
            func.max(TelemetryError.timestamp).label("last_seen"),
            func.count(distinct(TelemetryError.user_id)).label("affected_users"),
        )
        .where(TelemetryError.timestamp >= start, TelemetryError.timestamp <= end)
        .group_by(TelemetryError.error_type, TelemetryError.sanitized_message)
        .order_by(func.count().desc())
        .limit(limit)
    ).all()
    return [
        {
            "error_type": r.error_type, "message": r.sanitized_message,
            "count": int(r.total or 0), "last_seen": _iso(r.last_seen),
            "affected_users": int(r.affected_users or 0),
        }
        for r in rows
    ]


def recent_errors(
    session: Session, start: datetime, end: datetime, limit: int = 50,
    error_type: Optional[str] = None, endpoint: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Individual errors with the ids needed for drill-down to Langfuse."""
    where = _window(start, end, TelemetryError.timestamp)
    if error_type:
        where.append(TelemetryError.error_type == error_type)
    if endpoint:
        where.append(TelemetryError.endpoint == endpoint)

    rows = session.execute(
        select(TelemetryError)
        .where(and_(*where))
        .order_by(TelemetryError.timestamp.desc(), TelemetryError.id.desc())
        .limit(limit)
    ).scalars().all()

    return [
        {
            "error_id": r.error_id, "request_id": r.request_id, "trace_id": r.trace_id,
            "user_id": r.user_id, "endpoint": r.endpoint, "error_code": r.error_code,
            "error_type": r.error_type, "severity": r.severity,
            "message": r.sanitized_message, "timestamp": _iso(r.timestamp),
        }
        for r in rows
    ]


# ─── Feedback (§10) ──────────────────────────────────────────────────────────


def feedback_totals(
    session: Session, start: datetime, end: datetime, user_id: Optional[str] = None,
) -> dict[str, Any]:
    where = _window(start, end, TelemetryFeedback.timestamp)
    if user_id:
        where.append(TelemetryFeedback.user_id == user_id)

    row = session.execute(
        select(
            func.count().label("total"),
            func.sum(case((TelemetryFeedback.is_positive.is_(True), 1), else_=0)).label("positive"),
            func.avg(TelemetryFeedback.rating).label("avg_rating"),
        ).where(and_(*where))
    ).one()

    total = int(row.total or 0)
    positive = int(row.positive or 0)
    negative = total - positive

    # Feedback rate is against ANSWERS produced, not requests — the share of
    # answers that earned a response from the user.
    answers = int(session.scalar(
        select(func.count(TelemetryEvent.id)).where(
            TelemetryEvent.event_type == EventType.ANSWER_GENERATED.value,
            TelemetryEvent.timestamp >= start,
            TelemetryEvent.timestamp <= end,
        )
    ) or 0)

    # Counted as DISTINCT answers that received feedback, not total submissions:
    # one answer can be rated more than once (a user changes their mind, or rates
    # then adds a comment), and dividing raw submissions by answers produced a
    # nonsensical 200% in practice.
    rated_answers = int(session.scalar(
        select(func.count(distinct(TelemetryFeedback.trace_id))).where(
            and_(*where), TelemetryFeedback.trace_id.is_not(None)
        )
    ) or 0)

    return {
        "total_feedback": total,
        "positive_feedback": positive,
        "negative_feedback": negative,
        "positive_percent": _rate(positive, total),
        "negative_percent": _rate(negative, total),
        "feedback_rate": _rate(rated_answers, answers),
        "answers_generated": answers,
        "rated_answers": rated_answers,
        "avg_rating": round(float(row.avg_rating), 2) if row.avg_rating is not None else None,
    }


def feedback_over_time(
    session: Session, start: datetime, end: datetime,
) -> list[dict[str, Any]]:
    bucket = _bucket_expr(session, TelemetryFeedback.timestamp, _granularity_for(start, end))
    rows = session.execute(
        select(
            bucket.label("bucket"),
            func.count().label("total"),
            func.sum(case((TelemetryFeedback.is_positive.is_(True), 1), else_=0)).label("positive"),
        )
        .where(TelemetryFeedback.timestamp >= start, TelemetryFeedback.timestamp <= end)
        .group_by(bucket).order_by(bucket)
    ).all()
    return [
        {
            "bucket": r.bucket, "total": int(r.total or 0),
            "positive": int(r.positive or 0),
            "negative": int(r.total or 0) - int(r.positive or 0),
        }
        for r in rows
    ]


def recent_feedback(
    session: Session, start: datetime, end: datetime, limit: int = 50,
    user_id: Optional[str] = None, positive: Optional[bool] = None,
) -> list[dict[str, Any]]:
    where = _window(start, end, TelemetryFeedback.timestamp)
    if user_id:
        where.append(TelemetryFeedback.user_id == user_id)
    if positive is not None:
        where.append(TelemetryFeedback.is_positive.is_(positive))

    rows = session.execute(
        select(TelemetryFeedback)
        .where(and_(*where))
        .order_by(TelemetryFeedback.timestamp.desc(), TelemetryFeedback.id.desc())
        .limit(limit)
    ).scalars().all()

    return [
        {
            "feedback_id": r.feedback_id, "request_id": r.request_id,
            "trace_id": r.trace_id, "user_id": r.user_id, "session_id": r.session_id,
            "rating": r.rating, "is_positive": r.is_positive,
            "feedback": r.feedback, "timestamp": _iso(r.timestamp),
        }
        for r in rows
    ]


# ─── RAG / LLM aggregates (§8, §9) ───────────────────────────────────────────
# Deliberately thin. Langfuse owns detailed RAG/LLM observability; these are the
# aggregate counters a product dashboard needs, read back out of the small
# numeric payloads the pipeline emits on ANSWER_GENERATED / ANSWER_FAILED.


def _event_count(session: Session, start: datetime, end: datetime, event_type: EventType) -> int:
    return int(session.scalar(
        select(func.count(TelemetryEvent.id)).where(
            TelemetryEvent.event_type == event_type.value,
            TelemetryEvent.timestamp >= start,
            TelemetryEvent.timestamp <= end,
        )
    ) or 0)


def rag_llm_totals(session: Session, start: datetime, end: datetime) -> dict[str, Any]:
    queries = _event_count(session, start, end, EventType.QUERY_SUBMITTED)
    answers = _event_count(session, start, end, EventType.ANSWER_GENERATED)
    failures = _event_count(session, start, end, EventType.ANSWER_FAILED)
    chats_completed = _event_count(session, start, end, EventType.CHAT_COMPLETED)
    chats_failed = _event_count(session, start, end, EventType.CHAT_FAILED)

    attempts = answers + failures
    return {
        "query_count": queries,
        "answers_generated": answers,
        "answers_failed": failures,
        "chats_completed": chats_completed,
        "chats_failed": chats_failed,
        # Retrieval/LLM success is measured as answers produced over attempts.
        # Stage-level detail deliberately stays in Langfuse.
        "success_rate": _rate(answers, attempts),
        "failure_rate": _rate(failures, attempts),
        # Stage latencies come from the pipeline endpoints' own timings.
        "stage_latency": _stage_latency(session, start, end),
        "note": (
            "Aggregates only. Detailed prompts, completions, retrieved documents "
            "and generation spans remain in Langfuse, correlated by trace_id."
        ),
    }


def _stage_latency(session: Session, start: datetime, end: datetime) -> dict[str, Any]:
    """Average pipeline stage latencies, read from ANSWER_GENERATED payloads.

    Extracted in Python rather than SQL because `event_data` is a portable JSON
    string, not a queryable JSON column — but the row set is bounded by LIMIT, so
    this stays a small read rather than a table scan.
    """
    import json as _json

    rows = session.execute(
        select(TelemetryEvent.event_data)
        .where(
            TelemetryEvent.event_type == EventType.ANSWER_GENERATED.value,
            TelemetryEvent.timestamp >= start,
            TelemetryEvent.timestamp <= end,
            TelemetryEvent.event_data.is_not(None),
        )
        .order_by(TelemetryEvent.timestamp.desc())
        .limit(2000)
    ).scalars().all()

    keys = (
        "retrieval_ms", "rerank_ms", "generation_ms", "evaluation_ms",
        "retrieved_count",
    )
    sums: dict[str, float] = {k: 0.0 for k in keys}
    counts: dict[str, int] = {k: 0 for k in keys}
    rerank_used = 0

    for raw in rows:
        try:
            payload = _json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get("rerank_used"):
            rerank_used += 1
        for key in keys:
            value = payload.get(key)
            if isinstance(value, (int, float)):
                sums[key] += float(value)
                counts[key] += 1

    out: dict[str, Any] = {
        f"avg_{k}": (round(sums[k] / counts[k], 2) if counts[k] else None) for k in keys
    }
    out["sampled_answers"] = len(rows)
    out["rerank_usage_percent"] = _rate(rerank_used, len(rows))
    return out


# ─── Grounding / claim verification (Phase 2 dashboard gap) ─────────────────
# Same shape as rag_llm_totals/_stage_latency above: `event_data` is a
# portable JSON string, not a queryable JSON column, so this stays a
# bounded Python-side read (LIMIT'd) rather than SQL JSON extraction —
# deliberately consistent with the rest of this module rather than
# introducing a second way of reading payload fields. Grounding fields are
# nested under payload["grounding"], populated only when
# claim_verification_enabled produced a GroundingInfo (see chat.py's
# _evaluate_decide_and_finalize) — answers from a window/server with the
# feature off are correctly excluded, not counted as zero-claim passes.


def grounding_totals(session: Session, start: datetime, end: datetime) -> dict[str, Any]:
    import json as _json

    rows = session.execute(
        select(TelemetryEvent.event_data)
        .where(
            TelemetryEvent.event_type == EventType.ANSWER_GENERATED.value,
            TelemetryEvent.timestamp >= start,
            TelemetryEvent.timestamp <= end,
            TelemetryEvent.event_data.is_not(None),
        )
        .order_by(TelemetryEvent.timestamp.desc())
        .limit(2000)
    ).scalars().all()

    answers_with_grounding = 0
    verified_count = 0
    total_claims = 0
    total_supported = 0
    total_unsupported = 0
    total_contradicted = 0
    total_derived = 0
    total_calc_fired = 0
    total_repair_attempts = 0
    answers_with_repair = 0
    by_task_type: dict[str, int] = {}
    failure_reasons: dict[str, int] = {}
    cv_ms_sum = 0.0
    cv_ms_count = 0

    for raw in rows:
        try:
            payload = _json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        g = payload.get("grounding")
        if not isinstance(g, dict):
            continue
        answers_with_grounding += 1
        if g.get("verified"):
            verified_count += 1
        total_claims += int(g.get("claim_count") or 0)
        total_supported += int(g.get("supported_claim_count") or 0)
        total_unsupported += int(g.get("unsupported_claim_count") or 0)
        total_contradicted += int(g.get("contradicted_claim_count") or 0)
        total_derived += int(g.get("derived_claim_count") or 0)
        total_calc_fired += int(g.get("calculation_engine_fired_count") or 0)
        attempts = int(g.get("repair_attempts") or 0)
        total_repair_attempts += attempts
        if attempts:
            answers_with_repair += 1
        task_type = g.get("task_type")
        if task_type:
            by_task_type[task_type] = by_task_type.get(task_type, 0) + 1
        reason = g.get("failure_reason")
        if reason:
            failure_reasons[reason] = failure_reasons.get(reason, 0) + 1
        cvms = payload.get("claim_verification_ms")
        if isinstance(cvms, (int, float)):
            cv_ms_sum += float(cvms)
            cv_ms_count += 1

    return {
        "answers_with_grounding": answers_with_grounding,
        "verified_rate": _rate(verified_count, answers_with_grounding),
        "claim_support_rate": _rate(total_supported, total_claims),
        "total_claims": total_claims,
        "supported_claim_count": total_supported,
        "unsupported_claim_count": total_unsupported,
        "contradicted_claim_count": total_contradicted,
        "derived_claim_count": total_derived,
        "calculation_engine_fired_count": total_calc_fired,
        # Share of DERIVED claims where the deterministic engine actually
        # computed a result, vs. falling back to soft corroboration —
        # low values are a real signal (e.g. the single-evidence-chunk gap
        # fixed in calc_utils), not necessarily a problem with this metric.
        "calculation_engine_fire_rate": _rate(total_calc_fired, total_derived),
        "answers_with_repair": answers_with_repair,
        "repair_rate": _rate(answers_with_repair, answers_with_grounding),
        "avg_repair_attempts": (
            round(total_repair_attempts / answers_with_grounding, 2) if answers_with_grounding else None
        ),
        "avg_claim_verification_ms": round(cv_ms_sum / cv_ms_count, 2) if cv_ms_count else None,
        "by_task_type": [
            {"task_type": k, "count": v}
            for k, v in sorted(by_task_type.items(), key=lambda kv: -kv[1])
        ],
        "failure_reasons": [
            {"reason": k, "count": v}
            for k, v in sorted(failure_reasons.items(), key=lambda kv: -kv[1])
        ],
        "sampled_answers": len(rows),
        "note": (
            "Sampled from the most recent 2000 ANSWER_GENERATED events in the "
            "window (same bound as rag_llm_totals' stage latency). "
            "answers_with_grounding can be less than sampled_answers when "
            "claim_verification_enabled was off for part of the window."
        ),
    }


def grounding_over_time(session: Session, start: datetime, end: datetime) -> list[dict[str, Any]]:
    import json as _json

    granularity = _granularity_for(start, end)
    fmt = "%Y-%m-%dT%H:00" if granularity == "hour" else "%Y-%m-%d"

    rows = session.execute(
        select(TelemetryEvent.timestamp, TelemetryEvent.event_data)
        .where(
            TelemetryEvent.event_type == EventType.ANSWER_GENERATED.value,
            TelemetryEvent.timestamp >= start,
            TelemetryEvent.timestamp <= end,
            TelemetryEvent.event_data.is_not(None),
        )
        .order_by(TelemetryEvent.timestamp.asc())
        .limit(5000)
    ).all()

    buckets: dict[str, dict[str, int]] = {}
    for ts, raw in rows:
        try:
            payload = _json.loads(raw)
        except (TypeError, ValueError):
            continue
        g = payload.get("grounding") if isinstance(payload, dict) else None
        if not isinstance(g, dict):
            continue
        key = ts.strftime(fmt)
        bucket = buckets.setdefault(key, {"answers": 0, "verified": 0, "claims": 0, "supported": 0})
        bucket["answers"] += 1
        if g.get("verified"):
            bucket["verified"] += 1
        bucket["claims"] += int(g.get("claim_count") or 0)
        bucket["supported"] += int(g.get("supported_claim_count") or 0)

    return [
        {
            "bucket": key,
            "answers_with_grounding": bucket["answers"],
            "verified_rate": _rate(bucket["verified"], bucket["answers"]),
            "claim_support_rate": _rate(bucket["supported"], bucket["claims"]),
        }
        for key, bucket in sorted(buckets.items())
    ]


# ─── Token/latency usage dashboard ──────────────────────────────────────────


def usage_totals(
    session: Session, start: datetime, end: datetime,
    user_id: Optional[str] = None, model: Optional[str] = None,
) -> dict[str, Any]:
    """Headline numbers for the usage dashboard: requests, tokens, latency."""
    where = _window(start, end, TelemetryUsage.timestamp)
    if user_id:
        where.append(TelemetryUsage.user_id == user_id)
    if model:
        where.append(TelemetryUsage.model == model)

    row = session.execute(
        select(
            func.count().label("total"),
            func.coalesce(func.sum(TelemetryUsage.input_tokens), 0).label("input_tokens"),
            func.coalesce(func.sum(TelemetryUsage.output_tokens), 0).label("output_tokens"),
            func.avg(TelemetryUsage.latency_ms).label("avg_latency"),
            func.count(distinct(TelemetryUsage.user_id)).label("unique_users"),
        ).where(and_(*where))
    ).one()

    pcts = percentiles(session, TelemetryUsage.latency_ms, where)
    input_tokens = int(row.input_tokens or 0)
    output_tokens = int(row.output_tokens or 0)

    return {
        "total_requests": int(row.total or 0),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "avg_latency_ms": round(float(row.avg_latency), 2) if row.avg_latency is not None else None,
        "p50_latency_ms": pcts["p50"],
        "p95_latency_ms": pcts["p95"],
        "p99_latency_ms": pcts["p99"],
        "unique_users": int(row.unique_users or 0),
    }


def usage_over_time(
    session: Session, start: datetime, end: datetime, granularity: str = "day",
) -> list[dict[str, Any]]:
    """Input/output token sums and request count per bucket — the series behind
    the usage dashboard's daily/monthly charts. `granularity` is explicit
    ("day" or "month") rather than auto-selected from the window, since a
    monthly view needs an explicit month bucket regardless of range length."""
    where = _window(start, end, TelemetryUsage.timestamp)
    bucket = _bucket_expr(session, TelemetryUsage.timestamp, granularity)

    rows = session.execute(
        select(
            bucket.label("bucket"),
            func.count().label("total"),
            func.coalesce(func.sum(TelemetryUsage.input_tokens), 0).label("input_tokens"),
            func.coalesce(func.sum(TelemetryUsage.output_tokens), 0).label("output_tokens"),
            func.avg(TelemetryUsage.latency_ms).label("avg_latency"),
        )
        .where(and_(*where))
        .group_by(bucket)
        .order_by(bucket)
    ).all()

    return [
        {
            "bucket": r.bucket,
            "requests": int(r.total or 0),
            "input_tokens": int(r.input_tokens or 0),
            "output_tokens": int(r.output_tokens or 0),
            "total_tokens": int(r.input_tokens or 0) + int(r.output_tokens or 0),
            "avg_latency_ms": round(float(r.avg_latency), 2) if r.avg_latency is not None else None,
        }
        for r in rows
    ]


def top_users_by_tokens(
    session: Session, start: datetime, end: datetime, limit: int = 20,
) -> list[dict[str, Any]]:
    total_tokens = func.coalesce(
        func.sum(TelemetryUsage.input_tokens + TelemetryUsage.output_tokens), 0
    ).label("total_tokens")

    rows = session.execute(
        select(
            TelemetryUsage.user_id,
            total_tokens,
            func.count().label("request_count"),
            User.email, User.display_name,
        )
        .select_from(TelemetryUsage)
        .outerjoin(User, User.user_id == TelemetryUsage.user_id)
        .where(
            TelemetryUsage.timestamp >= start,
            TelemetryUsage.timestamp <= end,
            TelemetryUsage.user_id.is_not(None),
        )
        .group_by(TelemetryUsage.user_id, User.email, User.display_name)
        .order_by(total_tokens.desc())
        .limit(limit)
    ).all()

    return [
        {
            "user_id": r.user_id,
            "email": r.email,
            "display_name": r.display_name,
            "total_tokens": int(r.total_tokens or 0),
            "request_count": int(r.request_count or 0),
        }
        for r in rows
    ]


def top_models_by_tokens(
    session: Session, start: datetime, end: datetime, limit: int = 20,
) -> list[dict[str, Any]]:
    total_tokens = func.coalesce(
        func.sum(TelemetryUsage.input_tokens + TelemetryUsage.output_tokens), 0
    ).label("total_tokens")

    rows = session.execute(
        select(
            TelemetryUsage.model,
            total_tokens,
            func.count().label("request_count"),
            func.avg(TelemetryUsage.latency_ms).label("avg_latency"),
        )
        .where(
            TelemetryUsage.timestamp >= start,
            TelemetryUsage.timestamp <= end,
        )
        .group_by(TelemetryUsage.model)
        .order_by(total_tokens.desc())
        .limit(limit)
    ).all()

    return [
        {
            "model": r.model or "(unknown)",
            "total_tokens": int(r.total_tokens or 0),
            "request_count": int(r.request_count or 0),
            "avg_latency_ms": round(float(r.avg_latency), 2) if r.avg_latency is not None else None,
        }
        for r in rows
    ]


# ─── Shared ──────────────────────────────────────────────────────────────────


def _iso(value: Optional[datetime]) -> Optional[str]:
    """ISO-8601 with an explicit UTC offset.

    SQLite hands back naive datetimes (it has no timezone type), so without
    stamping UTC here the dashboard would render every timestamp in the viewer's
    local zone as though it were local time.
    """
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()
