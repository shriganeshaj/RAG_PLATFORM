"""
Tests for the application telemetry layer (§19).

Everything runs offline against an isolated SQLite database. The telemetry
writer is normally asynchronous; these tests drive it synchronously via
`flush_now()` so assertions are deterministic rather than racing a worker thread.

The most important test in this file is
`test_telemetry_database_failure_does_not_fail_the_request` — the spec's hard
requirement that telemetry can never take the application down.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.auth.models import User
from app.auth.security import (
    bearer_token,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.auth.service import AuthError, AuthService
from app.db.sql import Base
from app.telemetry import context as ctx
from app.telemetry import metrics
from app.telemetry.events import (
    EVENT_FEATURE,
    MEANINGFUL_EVENTS,
    ErrorCategory,
    EventType,
    Feature,
    Severity,
    category_for_status,
    classify_exception,
    sanitize_data,
    sanitize_text,
)
from app.telemetry.models import (
    TelemetryError,
    TelemetryEvent,
    TelemetryFeedback,
    TelemetryRequest,
    TelemetrySession,
)
from app.telemetry.tracker import TelemetryTracker

UTC = timezone.utc


def _settings(**overrides) -> SimpleNamespace:
    base = dict(
        telemetry_enabled=True,
        telemetry_queue_size=1000,
        telemetry_batch_size=100,
        telemetry_flush_interval=0.05,
        session_idle_timeout_minutes=30,
        environment="test",
        app_version="test-1.0",
        bcrypt_rounds=4,          # fast hashing in tests; 12 in production
        auth_admin_emails="",
        analytics_admin_token="",
        analytics_max_range_days=400,
        auth_enabled=True,
        jwt_secret="test-secret",
        jwt_algorithm="HS256",
        jwt_expire_minutes=60,
        admin_email_set=set(),
        auth_usable=True,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.fixture()
def db_factory():
    """Isolated in-memory database, shared across connections via StaticPool."""
    from sqlalchemy.pool import StaticPool

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


class SyncTracker(TelemetryTracker):
    """Tracker whose queue is drained on demand instead of by a worker thread."""

    def __init__(self, settings, session_factory):
        super().__init__(settings=settings, session_factory=session_factory)
        self._started = True   # accept submissions without starting a thread

    def flush_now(self) -> None:
        self._drain_once()


@pytest.fixture()
def tracker(db_factory):
    return SyncTracker(_settings(), db_factory)


@pytest.fixture(autouse=True)
def _clean_context():
    ctx.clear()
    yield
    ctx.clear()


# ─── Request telemetry (§1, §5) ──────────────────────────────────────────────


def test_request_telemetry_records_every_required_field(tracker, db_factory):
    tracker.track_request(
        request_id="req_1", endpoint="/api/chat", method="POST", status_code=200,
        latency_ms=123.4, user_id="usr_1", session_id="ses_1", trace_id="trace_1",
        is_meaningful=True,
    )
    tracker.flush_now()

    with db_factory() as db:
        row = db.scalar(select(TelemetryRequest))

    assert row.request_id == "req_1"
    assert row.trace_id == "trace_1"          # the Langfuse join key
    assert row.user_id == "usr_1"
    assert row.session_id == "ses_1"
    assert (row.endpoint, row.method, row.status_code) == ("/api/chat", "POST", 200)
    assert row.latency_ms == pytest.approx(123.4)
    assert row.environment == "test"
    assert row.app_version == "test-1.0"
    assert row.is_meaningful is True
    assert row.timestamp is not None


def test_request_analytics_computes_rates_and_percentiles(tracker, db_factory):
    for i in range(10):
        tracker.track_request(
            request_id=f"req_{i}", endpoint="/api/chat", method="POST",
            status_code=200 if i < 8 else 500, latency_ms=float((i + 1) * 10),
            user_id="usr_1", session_id="ses_1", trace_id=None, is_meaningful=True,
        )
    tracker.flush_now()

    with db_factory() as db:
        totals = metrics.request_totals(db, _ago(1), _now())

    assert totals["total_requests"] == 10
    assert totals["successful_requests"] == 8
    assert totals["failed_requests"] == 2
    assert totals["success_rate"] == 80.0
    assert totals["error_rate"] == 20.0
    assert totals["avg_latency_ms"] == pytest.approx(55.0)
    # Latencies are 10..100; percentiles must be ordered and inside the range.
    assert 10 <= totals["p50_latency_ms"] <= totals["p95_latency_ms"] <= totals["p99_latency_ms"] <= 100


def test_percentiles_are_none_for_an_empty_window(tracker, db_factory):
    with db_factory() as db:
        totals = metrics.request_totals(db, _ago(1), _now())
    # Honest "no data" rather than a misleading zero.
    assert totals["total_requests"] == 0
    assert totals["p95_latency_ms"] is None
    assert totals["avg_latency_ms"] is None


def test_requests_grouped_by_endpoint_status_and_method(tracker, db_factory):
    _seed_requests(tracker, [
        ("/api/chat", "POST", 200), ("/api/chat", "POST", 200),
        ("/api/chat", "POST", 500), ("/api/upload", "POST", 201),
    ])
    tracker.flush_now()

    with db_factory() as db:
        by_endpoint = {r["key"]: r["count"] for r in metrics.requests_by(
            db, _ago(1), _now(), TelemetryRequest.endpoint)}
        by_status = {r["key"]: r["count"] for r in metrics.requests_by(
            db, _ago(1), _now(), TelemetryRequest.status_code)}

    assert by_endpoint == {"/api/chat": 3, "/api/upload": 1}
    assert by_status == {"200": 2, "500": 1, "201": 1}


def test_endpoint_performance_identifies_slowest_and_most_errors(tracker, db_factory):
    for i in range(5):
        tracker.track_request(
            request_id=f"fast_{i}", endpoint="/api/collections", method="GET",
            status_code=200, latency_ms=5.0, user_id=None, session_id="s",
            trace_id=None, is_meaningful=False,
        )
    for i in range(5):
        tracker.track_request(
            request_id=f"slow_{i}", endpoint="/api/chat", method="POST",
            status_code=500 if i < 3 else 200, latency_ms=900.0, user_id=None,
            session_id="s", trace_id=None, is_meaningful=True,
        )
    tracker.flush_now()

    with db_factory() as db:
        rows = {r["endpoint"]: r for r in metrics.endpoint_performance(db, _ago(1), _now())}

    assert rows["/api/chat"]["failure_count"] == 3
    assert rows["/api/chat"]["error_rate"] == 60.0
    assert rows["/api/chat"]["p95_latency_ms"] > rows["/api/collections"]["p95_latency_ms"]


def test_slowest_requests_carry_ids_for_drill_down(tracker, db_factory):
    tracker.track_request(
        request_id="req_slow", endpoint="/api/chat", method="POST", status_code=200,
        latency_ms=5000.0, user_id="usr_1", session_id="ses_1",
        trace_id="trace_slow", is_meaningful=True,
    )
    tracker.track_request(
        request_id="req_fast", endpoint="/api/chat", method="POST", status_code=200,
        latency_ms=5.0, user_id="usr_1", session_id="ses_1", trace_id="t2",
        is_meaningful=True,
    )
    tracker.flush_now()

    with db_factory() as db:
        rows = metrics.slowest_requests(db, _ago(1), _now(), limit=1)

    assert rows[0]["request_id"] == "req_slow"
    assert rows[0]["trace_id"] == "trace_slow"   # criterion 24 starts here


# ─── Event tracking (§4) ─────────────────────────────────────────────────────


def test_event_tracking_stores_type_feature_and_sanitized_data(tracker, db_factory):
    tracker.track_event(
        EventType.CHAT_COMPLETED, {"latency_ms": 812, "blocked": False},
        user_id="usr_1", session_id="ses_1", request_id="req_1", trace_id="trace_1",
    )
    tracker.flush_now()

    with db_factory() as db:
        row = db.scalar(select(TelemetryEvent))

    assert row.event_type == "CHAT_COMPLETED"
    assert row.feature == Feature.CHAT.value
    assert row.trace_id == "trace_1"
    assert json.loads(row.event_data) == {"latency_ms": 812, "blocked": False}


def test_events_inherit_identity_from_the_ambient_context(tracker, db_factory):
    """A call site deep in the pipeline passes nothing but the event type."""
    ctx.bind(request_id="req_ctx", session_id="ses_ctx", endpoint="/api/chat")
    ctx.set_user_id("usr_ctx")
    ctx.set_trace_id("trace_ctx")

    tracker.track_event(EventType.SEARCH_PERFORMED, {"retrieved_count": 5})
    tracker.flush_now()

    with db_factory() as db:
        row = db.scalar(select(TelemetryEvent))

    assert (row.request_id, row.user_id, row.session_id, row.trace_id) == (
        "req_ctx", "usr_ctx", "ses_ctx", "trace_ctx"
    )


def test_every_event_type_maps_to_a_known_feature_or_is_deliberately_unmapped():
    """Guards the enum against drift: a new event type must be classified."""
    lifecycle = {
        EventType.USER_LOGIN, EventType.USER_LOGOUT,
        EventType.SESSION_STARTED, EventType.SESSION_ENDED,
        # A guardrail decision is a safety record, not product usage: it is not a "feature" and
        # must not count towards feature analytics or "active user" figures.
        EventType.GUARDRAIL_DECISION,
    }
    for event in EventType:
        if event in lifecycle:
            assert event not in EVENT_FEATURE
        else:
            assert event in EVENT_FEATURE, f"{event} has no feature mapping"


def test_meaningful_events_exclude_login_and_session_lifecycle():
    """§2: page loads and logins are not 'meaningful application actions'."""
    assert EventType.USER_LOGIN not in MEANINGFUL_EVENTS
    assert EventType.SESSION_STARTED not in MEANINGFUL_EVENTS
    assert EventType.CHAT_COMPLETED in MEANINGFUL_EVENTS
    assert EventType.DOCUMENT_UPLOADED in MEANINGFUL_EVENTS


# ─── Session tracking (§3) ───────────────────────────────────────────────────


def test_session_row_is_created_and_accumulates(tracker, db_factory):
    for i in range(3):
        tracker.track_request(
            request_id=f"req_{i}", endpoint="/api/chat", method="POST", status_code=200,
            latency_ms=10.0, user_id="usr_1", session_id="ses_1", trace_id=None,
            is_meaningful=True,
        )
    tracker.track_event(EventType.CHAT_COMPLETED, {}, user_id="usr_1", session_id="ses_1")
    tracker.flush_now()

    with db_factory() as db:
        row = db.scalar(select(TelemetrySession))

    assert row.session_id == "ses_1"
    assert row.user_id == "usr_1"
    assert row.request_count == 3
    assert row.chat_count == 1
    assert row.ended_at is None          # still live


def test_session_counts_accumulate_across_separate_batches(tracker, db_factory):
    tracker.track_request(
        request_id="a", endpoint="/e", method="POST", status_code=200, latency_ms=1.0,
        user_id=None, session_id="ses_1", trace_id=None, is_meaningful=True,
    )
    tracker.flush_now()
    tracker.track_request(
        request_id="b", endpoint="/e", method="POST", status_code=200, latency_ms=1.0,
        user_id=None, session_id="ses_1", trace_id=None, is_meaningful=True,
    )
    tracker.flush_now()

    with db_factory() as db:
        row = db.scalar(select(TelemetrySession))
    assert row.request_count == 2


def test_session_adopts_the_user_once_they_authenticate(tracker, db_factory):
    """A session starts anonymous and is attributed retroactively on login."""
    tracker.track_request(
        request_id="a", endpoint="/api/auth/login", method="POST", status_code=200,
        latency_ms=1.0, user_id=None, session_id="ses_1", trace_id=None,
        is_meaningful=True,
    )
    tracker.flush_now()
    tracker.track_request(
        request_id="b", endpoint="/api/chat", method="POST", status_code=200,
        latency_ms=1.0, user_id="usr_1", session_id="ses_1", trace_id=None,
        is_meaningful=True,
    )
    tracker.flush_now()

    with db_factory() as db:
        row = db.scalar(select(TelemetrySession))
    assert row.user_id == "usr_1"


def test_session_aggregates(tracker, db_factory):
    for sid in ("ses_1", "ses_2"):
        for i in range(2):
            tracker.track_request(
                request_id=f"{sid}_{i}", endpoint="/api/chat", method="POST",
                status_code=200, latency_ms=10.0, user_id="usr_1", session_id=sid,
                trace_id=None, is_meaningful=True,
            )
    tracker.flush_now()

    with db_factory() as db:
        totals = metrics.session_totals(db, _ago(1), _now())

    assert totals["total_sessions"] == 2
    assert totals["active_sessions"] == 2
    assert totals["avg_requests_per_session"] == pytest.approx(2.0)


def test_idle_sessions_are_closed_and_emit_session_ended(tracker, db_factory):
    with db_factory() as db:
        db.add(TelemetrySession(
            session_id="ses_old", user_id="usr_1",
            started_at=_now() - timedelta(hours=3),
            last_activity=_now() - timedelta(hours=2),
            request_count=4, chat_count=1,
        ))
        db.commit()

    tracker._close_idle_sessions()
    tracker.flush_now()

    with db_factory() as db:
        row = db.scalar(select(TelemetrySession))
        ended_events = db.scalars(
            select(TelemetryEvent).where(TelemetryEvent.event_type == "SESSION_ENDED")
        ).all()

    assert row.ended_at is not None
    assert row.duration_seconds == pytest.approx(3600.0, abs=5)
    assert len(ended_events) == 1


# ─── User analytics (§2) ─────────────────────────────────────────────────────


def _add_user(db, user_id: str, email: str, created_days_ago: int = 10, admin=False) -> User:
    user = User(
        user_id=user_id, email=email, password_hash="x", display_name=email.split("@")[0],
        is_admin=admin, created_at=_now() - timedelta(days=created_days_ago),
    )
    db.add(user)
    db.commit()
    return user


def test_dau_wau_mau_count_only_meaningful_activity(tracker, db_factory):
    with db_factory() as db:
        _add_user(db, "usr_1", "a@x.com")
        _add_user(db, "usr_2", "b@x.com")

    # usr_1 did something meaningful today.
    tracker.track_request(
        request_id="r1", endpoint="/api/chat", method="POST", status_code=200,
        latency_ms=1.0, user_id="usr_1", session_id="s1", trace_id=None,
        is_meaningful=True,
    )
    # usr_2 only loaded pages — explicitly NOT active usage per §2.
    tracker.track_request(
        request_id="r2", endpoint="/api/collections", method="GET", status_code=200,
        latency_ms=1.0, user_id="usr_2", session_id="s2", trace_id=None,
        is_meaningful=False,
    )
    tracker.flush_now()

    with db_factory() as db:
        totals = metrics.user_totals(db, _ago(1), _now())

    assert totals["total_users"] == 2
    assert totals["dau"] == 1
    assert totals["wau"] == 1
    assert totals["mau"] == 1
    assert totals["inactive_users"] == 1


def test_new_versus_returning_users(tracker, db_factory):
    with db_factory() as db:
        _add_user(db, "usr_new", "new@x.com", created_days_ago=0)
        _add_user(db, "usr_old", "old@x.com", created_days_ago=60)

    for uid in ("usr_new", "usr_old"):
        tracker.track_request(
            request_id=f"r_{uid}", endpoint="/api/chat", method="POST", status_code=200,
            latency_ms=1.0, user_id=uid, session_id=f"s_{uid}", trace_id=None,
            is_meaningful=True,
        )
    tracker.flush_now()

    with db_factory() as db:
        totals = metrics.user_totals(db, _ago(7), _now())

    assert totals["new_users"] == 1        # registered inside the window
    assert totals["returning_users"] == 1  # active now, registered before it


def test_dau_is_relative_to_now_not_the_selected_window(tracker, db_factory):
    """Selecting 'last 90 days' must not change what 'active today' means."""
    with db_factory() as db:
        _add_user(db, "usr_1", "a@x.com", created_days_ago=100)

    with db_factory() as db:
        db.add(TelemetryRequest(
            request_id="old", endpoint="/api/chat", method="POST", status_code=200,
            latency_ms=1.0, user_id="usr_1", session_id="s", is_meaningful=True,
            timestamp=_now() - timedelta(days=40),
        ))
        db.commit()

    with db_factory() as db:
        totals = metrics.user_totals(db, _ago(90), _now())

    assert totals["active_users"] == 1   # active within the 90-day window
    assert totals["dau"] == 0           # but not today
    assert totals["mau"] == 0           # nor in the last 30 days


def test_top_users_ranks_by_requests_and_sessions(tracker, db_factory):
    with db_factory() as db:
        _add_user(db, "usr_busy", "busy@x.com")
        _add_user(db, "usr_quiet", "quiet@x.com")

    for i in range(5):
        tracker.track_request(
            request_id=f"b{i}", endpoint="/api/chat", method="POST", status_code=200,
            latency_ms=1.0, user_id="usr_busy", session_id=f"s{i}", trace_id=None,
            is_meaningful=True,
        )
    tracker.track_request(
        request_id="q0", endpoint="/api/chat", method="POST", status_code=200,
        latency_ms=1.0, user_id="usr_quiet", session_id="sq", trace_id=None,
        is_meaningful=True,
    )
    tracker.flush_now()

    with db_factory() as db:
        top = metrics.top_users(db, _ago(1), _now())

    assert top[0]["user_id"] == "usr_busy"
    assert top[0]["request_count"] == 5
    assert top[0]["session_count"] == 5
    assert top[0]["email"] == "busy@x.com"


def test_user_detail_drill_down(tracker, db_factory):
    with db_factory() as db:
        _add_user(db, "usr_1", "a@x.com")

    tracker.track_request(
        request_id="r1", endpoint="/api/chat", method="POST", status_code=200,
        latency_ms=50.0, user_id="usr_1", session_id="s1", trace_id="t1",
        is_meaningful=True,
    )
    tracker.track_event(EventType.CHAT_COMPLETED, {}, user_id="usr_1", session_id="s1")
    tracker.track_event(EventType.DOCUMENT_UPLOADED, {}, user_id="usr_1", session_id="s1")
    tracker.track_error(
        ErrorCategory.LLM_ERROR, "boom", user_id="usr_1", endpoint="/api/chat"
    )
    tracker.track_feedback(rating=1, user_id="usr_1", session_id="s1", trace_id="t1")
    tracker.flush_now()

    with db_factory() as db:
        detail = metrics.user_detail(db, "usr_1", _ago(1), _now())

    assert detail["email"] == "a@x.com"
    assert detail["requests"]["total_requests"] == 1
    assert detail["chat_count"] == 1
    assert detail["document_upload_count"] == 1
    assert detail["error_count"] == 1
    assert detail["feedback_count"] == 1
    assert detail["positive_feedback_count"] == 1
    assert detail["session_count"] == 1


def test_last_active_is_stamped_only_by_meaningful_activity(tracker, db_factory):
    with db_factory() as db:
        _add_user(db, "usr_1", "a@x.com")

    tracker.track_request(
        request_id="r1", endpoint="/api/collections", method="GET", status_code=200,
        latency_ms=1.0, user_id="usr_1", session_id="s1", trace_id=None,
        is_meaningful=False,
    )
    tracker.flush_now()
    with db_factory() as db:
        assert db.scalar(select(User.last_active_at)) is None

    tracker.track_request(
        request_id="r2", endpoint="/api/chat", method="POST", status_code=200,
        latency_ms=1.0, user_id="usr_1", session_id="s1", trace_id=None,
        is_meaningful=True,
    )
    tracker.flush_now()
    with db_factory() as db:
        assert db.scalar(select(User.last_active_at)) is not None


# ─── Error tracking (§7) ─────────────────────────────────────────────────────


def test_error_tracking_records_every_required_field(tracker, db_factory):
    tracker.track_error(
        ErrorCategory.VECTOR_DB_ERROR, "Chroma unavailable",
        error_code="503", severity=Severity.CRITICAL, endpoint="/api/chat",
        user_id="usr_1", request_id="req_1", trace_id="trace_1",
    )
    tracker.flush_now()

    with db_factory() as db:
        row = db.scalar(select(TelemetryError))

    assert row.error_id.startswith("err_")
    assert row.error_type == "VECTOR_DB_ERROR"
    assert row.severity == "CRITICAL"
    assert row.error_code == "503"
    assert row.endpoint == "/api/chat"
    assert (row.request_id, row.trace_id, row.user_id) == ("req_1", "trace_1", "usr_1")
    assert "Chroma unavailable" in row.sanitized_message


@pytest.mark.parametrize("exc,expected", [
    (ValueError("bad"), ErrorCategory.VALIDATION_ERROR),
    (TimeoutError("slow"), ErrorCategory.INTERNAL_ERROR),
    (RuntimeError("x"), ErrorCategory.INTERNAL_ERROR),
])
def test_exception_classification(exc, expected):
    assert classify_exception(exc) == expected


def test_httpx_timeout_classifies_as_llm_timeout():
    import httpx

    assert classify_exception(httpx.ReadTimeout("slow")) == ErrorCategory.LLM_TIMEOUT
    assert classify_exception(httpx.ConnectError("down")) == ErrorCategory.LLM_ERROR


@pytest.mark.parametrize("status,expected", [
    (401, ErrorCategory.AUTH_ERROR),
    (403, ErrorCategory.AUTH_ERROR),
    (422, ErrorCategory.VALIDATION_ERROR),
    (429, ErrorCategory.RATE_LIMIT),
    (500, ErrorCategory.INTERNAL_ERROR),
])
def test_status_code_classification(status, expected):
    assert category_for_status(status) == expected


def test_track_exception_stores_no_stack_trace(tracker, db_factory):
    try:
        raise ValueError("something with a secret token=abcdef1234567890")
    except ValueError as exc:
        tracker.track_exception(exc, endpoint="/api/chat")
    tracker.flush_now()

    with db_factory() as db:
        row = db.scalar(select(TelemetryError))

    assert "ValueError" in row.sanitized_message
    assert "abcdef1234567890" not in row.sanitized_message
    assert "Traceback" not in row.sanitized_message


def test_error_aggregates_and_top_errors(tracker, db_factory):
    for _ in range(3):
        tracker.track_error(ErrorCategory.LLM_TIMEOUT, "LLM timed out", endpoint="/api/chat")
    tracker.track_error(ErrorCategory.RATE_LIMIT, "429", endpoint="/api/upload")
    _seed_requests(tracker, [("/api/chat", "POST", 200)] * 16)
    tracker.flush_now()

    with db_factory() as db:
        totals = metrics.error_totals(db, _ago(1), _now())
        top = metrics.top_errors(db, _ago(1), _now())

    assert totals["total_errors"] == 4
    assert totals["error_rate"] == 25.0     # 4 errors / 16 requests
    assert {r["key"] for r in totals["by_type"]} == {"LLM_TIMEOUT", "RATE_LIMIT"}
    assert top[0]["error_type"] == "LLM_TIMEOUT"
    assert top[0]["count"] == 3


# ─── Sanitization / privacy (§16) ────────────────────────────────────────────


@pytest.mark.parametrize("raw", [
    "password=hunter2",
    "api_key=sk-abcdefghijklmnopqrstuvwx",
    "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1MSJ9.abcdefghijk",
    "token: abc123def456ghi789",
    "secret=topsecretvalue",
])
def test_sanitize_text_redacts_credential_shapes(raw):
    cleaned = sanitize_text(raw)
    assert "[REDACTED]" in cleaned
    for leak in ("hunter2", "sk-abcdefghijklmnopqrstuvwx", "topsecretvalue", "abc123def456ghi789"):
        assert leak not in cleaned


def test_sanitize_data_redacts_by_key_name():
    cleaned = sanitize_data({
        "password": "hunter2",
        "api_key": "anything",
        "authorization": "Bearer xyz",
        "cookie": "session=1",
        "retrieved_count": 5,
        "nested": {"access_token": "leak", "ok": True},
    })
    assert cleaned["password"] == "[REDACTED]"
    assert cleaned["api_key"] == "[REDACTED]"
    assert cleaned["authorization"] == "[REDACTED]"
    assert cleaned["cookie"] == "[REDACTED]"
    assert cleaned["retrieved_count"] == 5          # innocuous data survives
    assert cleaned["nested"]["access_token"] == "[REDACTED]"
    assert cleaned["nested"]["ok"] is True


def test_sanitize_data_bounds_depth_and_size():
    deep = {"a": {"b": {"c": {"d": {"e": "too deep"}}}}}
    assert sanitize_data(deep)["a"]["b"]["c"]["d"] == "[TRUNCATED]"
    assert len(sanitize_data({"items": list(range(500))})["items"]) == 50


def test_sanitize_text_truncates_long_messages():
    cleaned = sanitize_text("x" * 5000)
    assert len(cleaned) <= 500
    assert cleaned.endswith("...")


def test_event_payloads_are_sanitized_on_the_way_in(tracker, db_factory):
    """Redaction happens at the choke point, so no call site can leak."""
    tracker.track_event(EventType.USER_LOGIN, {"password": "hunter2", "method": "password"})
    tracker.flush_now()

    with db_factory() as db:
        data = json.loads(db.scalar(select(TelemetryEvent.event_data)))

    assert data["password"] == "[REDACTED]"
    assert data["method"] == "password"


# ─── Feedback (§10) ──────────────────────────────────────────────────────────


def test_feedback_tracking_and_correlation(tracker, db_factory):
    feedback_id = tracker.track_feedback(
        rating=-1, feedback="answer was wrong", request_id="req_1",
        trace_id="trace_1", user_id="usr_1", session_id="ses_1",
    )
    tracker.flush_now()

    with db_factory() as db:
        row = db.scalar(select(TelemetryFeedback))
        event = db.scalar(
            select(TelemetryEvent).where(TelemetryEvent.event_type == "FEEDBACK_SUBMITTED")
        )

    assert row.feedback_id == feedback_id
    assert row.is_positive is False
    assert row.rating == -1
    assert row.feedback == "answer was wrong"
    # The link that makes a bad answer investigable.
    assert (row.request_id, row.trace_id) == ("req_1", "trace_1")
    assert event is not None


def test_feedback_aggregates_and_rate(tracker, db_factory):
    for _ in range(3):
        tracker.track_event(EventType.ANSWER_GENERATED, {}, user_id="usr_1")
    tracker.track_feedback(rating=1, user_id="usr_1")
    tracker.track_feedback(rating=-1, user_id="usr_1")
    tracker.flush_now()

    with db_factory() as db:
        totals = metrics.feedback_totals(db, _ago(1), _now())

    assert totals["total_feedback"] == 2
    assert totals["positive_feedback"] == 1
    assert totals["negative_feedback"] == 1
    assert totals["positive_percent"] == 50.0
    # Feedback rate is against answers produced, not requests.
    assert totals["answers_generated"] == 3


def test_feedback_rate_cannot_exceed_one_hundred_percent(tracker, db_factory):
    """One answer can be rated more than once. Counting raw submissions against
    answers produced a 200% "feedback rate" in a live run; the rate is the share
    of DISTINCT answers that received feedback."""
    tracker.track_event(EventType.ANSWER_GENERATED, {}, trace_id="trace_1")
    tracker.track_feedback(rating=-1, trace_id="trace_1")
    tracker.track_feedback(rating=1, trace_id="trace_1")   # same answer, rated twice
    tracker.flush_now()

    with db_factory() as db:
        totals = metrics.feedback_totals(db, _ago(1), _now())

    assert totals["total_feedback"] == 2
    assert totals["answers_generated"] == 1
    assert totals["rated_answers"] == 1
    assert totals["feedback_rate"] == 100.0


# ─── Feature analytics (§11) ─────────────────────────────────────────────────


def test_feature_usage_counts_unique_users_and_adoption(tracker, db_factory):
    with db_factory() as db:
        _add_user(db, "usr_1", "a@x.com")
        _add_user(db, "usr_2", "b@x.com")
        _add_user(db, "usr_3", "c@x.com")
        _add_user(db, "usr_4", "d@x.com")

    tracker.track_event(EventType.CHAT_COMPLETED, {}, user_id="usr_1")
    tracker.track_event(EventType.CHAT_COMPLETED, {}, user_id="usr_1")
    tracker.track_event(EventType.CHAT_COMPLETED, {}, user_id="usr_2")
    tracker.track_event(EventType.DOCUMENT_UPLOADED, {}, user_id="usr_1")
    tracker.flush_now()

    with db_factory() as db:
        features = {f["feature"]: f for f in metrics.feature_usage(db, _ago(1), _now())}

    assert features["chat"]["usage_count"] == 3
    assert features["chat"]["unique_users"] == 2
    assert features["chat"]["adoption_percent"] == 50.0    # 2 of 4 users
    assert features["document_upload"]["unique_users"] == 1
    # Unused features are reported as zero rather than omitted.
    assert features["feedback"]["usage_count"] == 0


# ─── RAG / LLM aggregates (§8, §9) ───────────────────────────────────────────


def test_rag_aggregates_read_stage_latency_without_duplicating_langfuse(tracker, db_factory):
    tracker.track_event(EventType.ANSWER_GENERATED, {
        "retrieval_ms": 100.0, "rerank_ms": 200.0, "generation_ms": 300.0,
        "retrieved_count": 5, "rerank_used": True, "model": "gemma",
    })
    tracker.track_event(EventType.ANSWER_FAILED, {"reason": "low_faithfulness"})
    tracker.flush_now()

    with db_factory() as db:
        rag = metrics.rag_llm_totals(db, _ago(1), _now())

    assert rag["answers_generated"] == 1
    assert rag["answers_failed"] == 1
    assert rag["success_rate"] == 50.0
    assert rag["stage_latency"]["avg_retrieval_ms"] == pytest.approx(100.0)
    assert rag["stage_latency"]["avg_generation_ms"] == pytest.approx(300.0)
    assert rag["stage_latency"]["avg_retrieved_count"] == pytest.approx(5.0)
    # Measured over sampled ANSWER_GENERATED events, of which the single one
    # used reranking — the failed answer produced no stage timings to sample.
    assert rag["stage_latency"]["rerank_usage_percent"] == 100.0
    assert rag["stage_latency"]["sampled_answers"] == 1


# ─── Grounding / claim verification (Phase 2 dashboard gap) ─────────────────


def _grounding_event(**overrides) -> dict:
    base = {
        "verified": True,
        "task_type": "fact_lookup",
        "claim_count": 2,
        "supported_claim_count": 2,
        "unsupported_claim_count": 0,
        "contradicted_claim_count": 0,
        "derived_claim_count": 0,
        "claim_support_rate": 1.0,
        "repair_attempts": 0,
        "failure_reason": None,
        "calculation_engine_fired_count": 0,
    }
    base.update(overrides)
    return base


def test_grounding_totals_aggregates_claim_counts_and_verified_rate(tracker, db_factory):
    tracker.track_event(EventType.ANSWER_GENERATED, {
        "grounding": _grounding_event(),
        "claim_verification_ms": 500.0,
    })
    tracker.track_event(EventType.ANSWER_GENERATED, {
        "grounding": _grounding_event(
            verified=False, claim_count=3, supported_claim_count=1,
            unsupported_claim_count=2,
        ),
        "claim_verification_ms": 700.0,
    })
    tracker.flush_now()

    with db_factory() as db:
        g = metrics.grounding_totals(db, _ago(1), _now())

    assert g["answers_with_grounding"] == 2
    assert g["verified_rate"] == 50.0
    assert g["total_claims"] == 5
    assert g["supported_claim_count"] == 3
    assert g["claim_support_rate"] == 60.0
    assert g["avg_claim_verification_ms"] == pytest.approx(600.0)


def test_grounding_totals_ignores_answers_with_no_grounding_payload(tracker, db_factory):
    """Feature-off answers (no `grounding` key at all) must not be counted as
    zero-claim passes — they are absent from the aggregate entirely."""
    tracker.track_event(EventType.ANSWER_GENERATED, {"retrieval_ms": 10.0})
    tracker.flush_now()

    with db_factory() as db:
        g = metrics.grounding_totals(db, _ago(1), _now())

    assert g["answers_with_grounding"] == 0
    assert g["sampled_answers"] == 1
    assert g["verified_rate"] == 0.0
    assert g["claim_support_rate"] == 0.0


def test_grounding_totals_tracks_repair_and_calculation_engine_fire_rate(tracker, db_factory):
    tracker.track_event(EventType.ANSWER_GENERATED, {
        "grounding": _grounding_event(derived_claim_count=2, calculation_engine_fired_count=1, repair_attempts=1),
    })
    tracker.track_event(EventType.ANSWER_GENERATED, {
        "grounding": _grounding_event(derived_claim_count=1, calculation_engine_fired_count=1, repair_attempts=0),
    })
    tracker.flush_now()

    with db_factory() as db:
        g = metrics.grounding_totals(db, _ago(1), _now())

    assert g["derived_claim_count"] == 3
    assert g["calculation_engine_fired_count"] == 2
    assert g["calculation_engine_fire_rate"] == pytest.approx(2 / 3 * 100, abs=0.01)
    assert g["answers_with_repair"] == 1
    assert g["repair_rate"] == 50.0


def test_grounding_totals_groups_by_task_type_and_failure_reason(tracker, db_factory):
    tracker.track_event(EventType.ANSWER_GENERATED, {"grounding": _grounding_event(task_type="calculation")})
    tracker.track_event(EventType.ANSWER_GENERATED, {"grounding": _grounding_event(task_type="calculation")})
    tracker.track_event(EventType.ANSWER_GENERATED, {
        "grounding": _grounding_event(verified=False, failure_reason="insufficient_evidence"),
    })
    tracker.flush_now()

    with db_factory() as db:
        g = metrics.grounding_totals(db, _ago(1), _now())

    assert {"task_type": "calculation", "count": 2} in g["by_task_type"]
    assert {"reason": "insufficient_evidence", "count": 1} in g["failure_reasons"]


def test_grounding_over_time_buckets_verified_and_support_rate(tracker, db_factory):
    tracker.track_event(EventType.ANSWER_GENERATED, {"grounding": _grounding_event()})
    tracker.flush_now()

    with db_factory() as db:
        buckets = metrics.grounding_over_time(db, _ago(1), _now())

    assert len(buckets) == 1
    assert buckets[0]["answers_with_grounding"] == 1
    assert buckets[0]["verified_rate"] == 100.0
    assert buckets[0]["claim_support_rate"] == 100.0


def test_grounding_analytics_wired_into_chat_telemetry_payload():
    """Structural check that chat.py's outcome dict, when grounding is
    present, carries exactly the fields grounding_totals()/
    grounding_over_time() read — a renamed or dropped field here would
    silently zero the dashboard instead of failing loudly."""
    import inspect

    from app.api import chat as chat_module

    source = inspect.getsource(chat_module._evaluate_decide_and_finalize)
    for field in (
        "verified", "task_type", "claim_count", "supported_claim_count",
        "unsupported_claim_count", "contradicted_claim_count", "derived_claim_count",
        "claim_support_rate", "repair_attempts", "failure_reason",
        "calculation_engine_fired_count",
    ):
        assert f'"{field}"' in source, f"outcome['grounding'] is missing field {field!r}"


def test_no_telemetry_table_stores_prompts_or_documents():
    """§8/§9 as a structural guarantee, not a convention: there is nowhere to
    put a prompt or a retrieved document even if a future call site tried."""
    forbidden = {"prompt", "completion", "answer", "response", "documents", "context", "chunks"}
    for model in (TelemetryRequest, TelemetryEvent, TelemetryError, TelemetrySession):
        columns = {c.name for c in model.__table__.columns}
        assert not (columns & forbidden), f"{model.__tablename__} exposes {columns & forbidden}"


# ─── Telemetry failure isolation (§17) ───────────────────────────────────────


def test_submitting_never_raises_when_the_queue_is_full(db_factory):
    tracker = SyncTracker(_settings(telemetry_queue_size=2), db_factory)
    for i in range(20):
        tracker.track_request(
            request_id=f"r{i}", endpoint="/e", method="GET", status_code=200,
            latency_ms=1.0, user_id=None, session_id=None, trace_id=None,
            is_meaningful=False,
        )
    # Drops are counted, not raised, and not blocking.
    assert tracker.dropped_count > 0
    assert tracker.stats()["dropped"] == tracker.dropped_count


def test_a_failing_flush_is_swallowed_and_counted(db_factory):
    class Broken(SyncTracker):
        def _write_batch(self, buffer):
            raise RuntimeError("telemetry database is down")

    tracker = Broken(_settings(), db_factory)
    tracker.track_event(EventType.CHAT_COMPLETED, {})
    tracker.flush_now()   # must not raise

    assert tracker.failed_flushes == 1
    assert "telemetry database is down" in tracker.stats()["last_error"]


def test_disabled_telemetry_writes_nothing(db_factory):
    tracker = SyncTracker(_settings(telemetry_enabled=False), db_factory)
    tracker.track_request(
        request_id="r", endpoint="/e", method="GET", status_code=200, latency_ms=1.0,
        user_id=None, session_id=None, trace_id=None, is_meaningful=False,
    )
    tracker.flush_now()

    with db_factory() as db:
        assert db.scalar(select(func.count(TelemetryRequest.id))) == 0


def test_telemetry_database_failure_does_not_fail_the_request(monkeypatch):
    """The spec's hard requirement: with telemetry storage completely broken, the
    API must still serve the user's request normally.

    Exercised end-to-end through the real middleware, with every database write
    raising — the failure has to be contained by the tracker and the middleware,
    not by the endpoint.
    """
    from app.telemetry.middleware import TelemetryMiddleware

    class DeadDatabase(TelemetryTracker):
        def __init__(self):
            super().__init__(settings=_settings(), session_factory=None)
            self._started = True
            self.attempts = 0

        def _write_batch(self, buffer):
            self.attempts += 1
            raise RuntimeError("telemetry database is unreachable")

        def flush_now(self):
            self._drain_once()

    tracker = DeadDatabase()

    app = FastAPI()
    app.add_middleware(TelemetryMiddleware, tracker=tracker)

    @app.get("/api/thing")
    def thing():
        return {"ok": True}

    client = TestClient(app)
    response = client.get("/api/thing")

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    # The correlation header is still issued, because it never depended on the DB.
    assert response.headers.get("X-Request-Id", "").startswith("req_")

    # And the write really was attempted and really did fail.
    tracker.flush_now()
    assert tracker.attempts >= 1
    assert tracker.failed_flushes >= 1


def test_endpoint_exception_is_recorded_and_still_raised(monkeypatch):
    """Telemetry observes failures without changing them: the client must get the
    same 500 it would have received with telemetry uninstalled."""
    from app.telemetry.middleware import TelemetryMiddleware

    tracker = SyncTracker(_settings(), None)
    recorded: list = []
    tracker.track_exception = lambda exc, **kw: recorded.append(exc)  # type: ignore[assignment]

    app = FastAPI()
    app.add_middleware(TelemetryMiddleware, tracker=tracker)

    @app.get("/api/boom")
    def boom():
        raise ValueError("kaboom")

    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/api/boom")

    assert response.status_code == 500
    assert len(recorded) == 1
    assert isinstance(recorded[0], ValueError)


def test_middleware_records_status_latency_and_session_cookie():
    from app.telemetry.middleware import SESSION_COOKIE, TelemetryMiddleware

    tracker = SyncTracker(_settings(), None)
    captured: list[dict] = []
    tracker.track_request = lambda **kw: captured.append(kw)  # type: ignore[assignment]

    app = FastAPI()
    app.add_middleware(TelemetryMiddleware, tracker=tracker)

    @app.get("/api/read")
    def read():
        return {"ok": True}

    @app.post("/api/write")
    def write():
        return {"ok": True}

    client = TestClient(app)

    read_response = client.get("/api/read")
    assert SESSION_COOKIE in read_response.cookies  # session established
    assert captured[-1]["status_code"] == 200
    assert captured[-1]["latency_ms"] >= 0
    # §2: a GET is a page load, not active usage.
    assert captured[-1]["is_meaningful"] is False

    client.post("/api/write")
    assert captured[-1]["is_meaningful"] is True


def test_middleware_groups_by_route_template_not_concrete_path():
    """Otherwise endpoint analytics shatters into one bucket per id, and the
    endpoint column stores identifiers it has no reason to keep."""
    from app.telemetry.middleware import TelemetryMiddleware

    tracker = SyncTracker(_settings(), None)
    captured: list[dict] = []
    tracker.track_request = lambda **kw: captured.append(kw)  # type: ignore[assignment]

    app = FastAPI()
    app.add_middleware(TelemetryMiddleware, tracker=tracker)

    @app.get("/api/documents/{document_id}")
    def get_doc(document_id: str):
        return {"id": document_id}

    client = TestClient(app)
    client.get("/api/documents/doc_abc123")
    client.get("/api/documents/doc_xyz789")

    assert {c["endpoint"] for c in captured} == {"/api/documents/{document_id}"}


def test_health_and_analytics_paths_are_excluded_from_telemetry():
    """Health probes would swamp request analytics, and the dashboard polling
    itself would look like user traffic."""
    from app.telemetry.middleware import TelemetryMiddleware

    tracker = SyncTracker(_settings(), None)
    captured: list[dict] = []
    tracker.track_request = lambda **kw: captured.append(kw)  # type: ignore[assignment]

    app = FastAPI()
    app.add_middleware(TelemetryMiddleware, tracker=tracker)

    @app.get("/api/health")
    def health():
        return {"ok": True}

    @app.get("/api/analytics/overview")
    def overview():
        return {"ok": True}

    @app.get("/api/chat")
    def chat():
        return {"ok": True}

    client = TestClient(app)
    client.get("/api/health")
    client.get("/api/analytics/overview")
    client.get("/api/chat")

    assert [c["endpoint"] for c in captured] == ["/api/chat"]


# ─── Langfuse correlation (§18) ──────────────────────────────────────────────


def test_trace_id_links_telemetry_to_langfuse(tracker, db_factory):
    """The join key that makes criterion 24 work: user → request → trace_id →
    Langfuse. Telemetry stores the id, never Langfuse's contents."""
    ctx.bind(request_id="req_1", session_id="ses_1")
    ctx.set_user_id("usr_1")
    ctx.set_trace_id("trace_abc")

    tracker.track_request(
        request_id="req_1", endpoint="/api/chat", method="POST", status_code=200,
        latency_ms=10.0, user_id="usr_1", session_id="ses_1", trace_id="trace_abc",
        is_meaningful=True,
    )
    tracker.track_event(EventType.ANSWER_GENERATED, {"generation_ms": 100})
    tracker.track_error(ErrorCategory.LLM_ERROR, "flaky")
    tracker.track_feedback(rating=-1, feedback="wrong")
    tracker.flush_now()

    with db_factory() as db:
        assert db.scalar(select(TelemetryRequest.trace_id)) == "trace_abc"
        assert db.scalar(select(TelemetryEvent.trace_id)) == "trace_abc"
        assert db.scalar(select(TelemetryError.trace_id)) == "trace_abc"
        assert db.scalar(select(TelemetryFeedback.trace_id)) == "trace_abc"


def test_langfuse_url_is_derived_from_the_shared_trace_id(monkeypatch):
    """The URL is reproducible from our own trace_id because Langfuse's id is
    seeded from it — so no second identifier has to be stored."""
    from app.services.observability.observability_service import ObservabilityService

    class FakeLangfuse:
        def create_trace_id(self, seed):
            return f"lf-{seed}"

    service = ObservabilityService.__new__(ObservabilityService)
    service._langfuse = FakeLangfuse()

    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: _settings(langfuse_project_id="proj_1", langfuse_host="https://lf.example.com/"),
    )
    assert service.langfuse_trace_url("trace_abc") == (
        "https://lf.example.com/project/proj_1/traces/lf-trace_abc"
    )


def test_langfuse_url_is_none_when_unconfigured(monkeypatch):
    from app.services.observability.observability_service import ObservabilityService

    service = ObservabilityService.__new__(ObservabilityService)

    # Langfuse disabled entirely.
    service._langfuse = None
    assert service.langfuse_trace_url("trace_abc") is None

    # Enabled but no project id — trace URLs are project-scoped.
    class FakeLangfuse:
        def create_trace_id(self, seed):
            return f"lf-{seed}"

    service._langfuse = FakeLangfuse()
    monkeypatch.setattr(
        "app.core.config.get_settings", lambda: _settings(langfuse_project_id="")
    )
    assert service.langfuse_trace_url("trace_abc") is None


def test_module_level_helpers_never_raise(monkeypatch):
    """`track_event`/`track_error` are called from application code paths, so
    they must be safe even if the tracker itself explodes."""
    import app.telemetry as telemetry

    class Exploding:
        def track_event(self, *a, **k):
            raise RuntimeError("boom")

        def track_error(self, *a, **k):
            raise RuntimeError("boom")

        def track_exception(self, *a, **k):
            raise RuntimeError("boom")

    monkeypatch.setattr("app.telemetry.tracker.get_tracker", lambda: Exploding())

    telemetry.track_event(EventType.CHAT_COMPLETED, {})
    telemetry.track_error(ErrorCategory.LLM_ERROR, "x")
    telemetry.track_exception(ValueError("x"))


# ─── Auth ────────────────────────────────────────────────────────────────────


def test_password_hashing_roundtrip_and_rejection():
    hashed = hash_password("correct horse battery staple", rounds=4)
    assert hashed != "correct horse battery staple"
    assert verify_password("correct horse battery staple", hashed)
    assert not verify_password("wrong", hashed)


def test_long_passwords_are_not_silently_truncated():
    """bcrypt ignores input past 72 bytes; the SHA-256 pre-hash removes that
    limit, so two long passwords sharing a prefix must not be interchangeable."""
    a = "x" * 100 + "AAAA"
    b = "x" * 100 + "BBBB"
    hashed = hash_password(a, rounds=4)
    assert verify_password(a, hashed)
    assert not verify_password(b, hashed)


def test_malformed_hash_returns_false_instead_of_raising():
    assert verify_password("anything", "not-a-bcrypt-hash") is False


def test_jwt_roundtrip_and_rejection():
    token = create_access_token("usr_1", "secret", expire_minutes=60)
    claims = decode_access_token(token, "secret")
    assert claims["sub"] == "usr_1"
    # Wrong key, garbage, and empty all fail closed rather than raising.
    assert decode_access_token(token, "other-secret") is None
    assert decode_access_token("garbage", "secret") is None
    assert decode_access_token("", "secret") is None


def test_expired_token_is_rejected():
    token = create_access_token("usr_1", "secret", expire_minutes=-1)
    assert decode_access_token(token, "secret") is None


def test_token_carries_no_authorization_claims():
    """Admin is re-read from the database per request, so revoking it takes
    effect immediately rather than at token expiry."""
    claims = decode_access_token(create_access_token("usr_1", "s"), "s")
    assert set(claims) == {"sub", "iat", "exp", "jti"}
    assert "is_admin" not in claims
    assert "email" not in claims


@pytest.mark.parametrize("header,expected", [
    ("Bearer abc", "abc"),
    ("bearer abc", "abc"),
    ("Basic abc", None),
    ("abc", None),
    ("Bearer ", None),
    (None, None),
])
def test_bearer_token_extraction(header, expected):
    assert bearer_token(header) == expected


def test_registration_and_authentication(db_factory):
    auth = AuthService(settings=_settings())
    with db_factory() as db:
        user = auth.register(db, "  User@Example.COM ", "correct-horse-battery-1", "User")
        assert user.email == "user@example.com"       # normalized
        assert user.user_id.startswith("usr_")
        assert user.is_admin is False

        assert auth.authenticate(db, "user@example.com", "correct-horse-battery-1").user_id == user.user_id
        with pytest.raises(AuthError) as exc:
            auth.authenticate(db, "user@example.com", "wrong")
        assert exc.value.status_code == 401


def test_duplicate_registration_is_rejected(db_factory):
    auth = AuthService(settings=_settings())
    with db_factory() as db:
        auth.register(db, "a@x.com", "correct-horse-battery-1")
        with pytest.raises(AuthError) as exc:
            auth.register(db, "a@x.com", "correct-horse-battery-1")
        assert exc.value.status_code == 409


def test_login_failure_message_does_not_reveal_whether_the_account_exists(db_factory):
    auth = AuthService(settings=_settings())
    with db_factory() as db:
        auth.register(db, "a@x.com", "correct-horse-battery-1")
        with pytest.raises(AuthError) as missing:
            auth.authenticate(db, "nobody@x.com", "correct-horse-battery-1")
        with pytest.raises(AuthError) as wrong:
            auth.authenticate(db, "a@x.com", "wrong-password")
    assert missing.value.message == wrong.value.message


def test_admin_is_never_granted_by_registering_an_email(db_factory):
    """AUTH_ADMIN_EMAILS used to promote whoever registered an address first. It is
    ignored now: registration only ever yields the self-service default role."""
    settings = _settings(admin_email_set={"boss@x.com"}, auth_admin_emails="boss@x.com")
    auth = AuthService(settings=settings)
    with db_factory() as db:
        boss = auth.register(db, "boss@x.com", "correct-horse-battery-1")
        assert boss.is_admin is False and boss.role == "user"
        assert auth.register(db, "peon@x.com", "correct-horse-battery-1").is_admin is False


def test_admin_is_created_only_by_explicit_provisioning(db_factory):
    auth = AuthService(settings=_settings())
    with db_factory() as db:
        boss = auth.provision_super_admin(db, "boss@x.com", "correct-horse-battery-1")
        assert boss.is_admin is True and boss.role == "super_admin"
        with pytest.raises(AuthError):  # no silent takeover of an existing account
            auth.provision_super_admin(db, "boss@x.com", "correct-horse-battery-1")


def test_admin_flag_resyncs_from_role_on_login(db_factory):
    """is_admin is a denormalised copy of role; login repairs any drift."""
    with db_factory() as db:
        user = AuthService(settings=_settings()).register(db, "boss@x.com", "correct-horse-battery-1")
        user.role = "admin"          # role changed out-of-band, flag left stale
        db.commit()
        assert user.is_admin is False

    with db_factory() as db:
        assert AuthService(settings=_settings()).authenticate(
            db, "boss@x.com", "correct-horse-battery-1").is_admin is True


@pytest.mark.parametrize("email", ["", "no-at-sign", "@x.com", "a@"])
def test_invalid_emails_are_rejected(db_factory, email):
    auth = AuthService(settings=_settings())
    with db_factory() as db:
        with pytest.raises(AuthError):
            auth.register(db, email, "correct-horse-battery-1")


def test_short_passwords_are_rejected(db_factory):
    auth = AuthService(settings=_settings())
    with db_factory() as db:
        with pytest.raises(AuthError):
            auth.register(db, "a@x.com", "short")


# ─── Date filters (§15) ──────────────────────────────────────────────────────


def _range(**params):
    from app.api.analytics import resolve_date_range

    return resolve_date_range(**params)


def test_bare_end_date_covers_the_whole_day():
    """'Today → today' must mean the whole day, not an empty midnight window."""
    window = _range(start_date="2026-08-17", end_date="2026-08-17")
    assert window.start.hour == 0 and window.start.minute == 0
    assert window.end.hour == 23 and window.end.minute == 59
    assert window.start.tzinfo == UTC and window.end.tzinfo == UTC


def test_iso_timestamps_are_normalized_to_utc():
    window = _range(start_date="2026-08-17T10:00:00+05:30", end_date="2026-08-17T12:00:00Z")
    assert window.start.tzinfo == UTC
    assert window.start.hour == 4 and window.start.minute == 30   # 10:00 IST
    assert window.end.hour == 12


def test_default_window_is_the_last_seven_days():
    window = _range()
    assert 6.9 < window.days < 7.1


def test_inverted_range_is_rejected():
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        _range(start_date="2026-08-20", end_date="2026-08-10")
    assert exc.value.status_code == 400


def test_absurd_range_is_rejected():
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        _range(start_date="1990-01-01", end_date="2026-08-17")
    assert exc.value.status_code == 400


def test_malformed_date_is_rejected():
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        _range(start_date="not-a-date")
    assert exc.value.status_code == 400


def test_date_filters_actually_scope_the_aggregates(tracker, db_factory):
    with db_factory() as db:
        db.add_all([
            TelemetryRequest(
                request_id="old", endpoint="/e", method="GET", status_code=200,
                latency_ms=1.0, is_meaningful=False, timestamp=_now() - timedelta(days=40),
            ),
            TelemetryRequest(
                request_id="recent", endpoint="/e", method="GET", status_code=200,
                latency_ms=1.0, is_meaningful=False, timestamp=_now() - timedelta(hours=1),
            ),
        ])
        db.commit()

    with db_factory() as db:
        assert metrics.request_totals(db, _ago(7), _now())["total_requests"] == 1
        assert metrics.request_totals(db, _ago(60), _now())["total_requests"] == 2


def test_time_buckets_switch_granularity_with_the_window(tracker, db_factory):
    _seed_requests(tracker, [("/e", "GET", 200)])
    tracker.flush_now()

    with db_factory() as db:
        hourly = metrics.requests_over_time(db, _ago(1), _now())
        daily = metrics.requests_over_time(db, _ago(30), _now())

    assert "T" in hourly[0]["bucket"]      # hour buckets for a short window
    assert "T" not in daily[0]["bucket"]   # day buckets for a long one


# ─── Authorization (§16) ─────────────────────────────────────────────────────


def _auth_app(db_factory, settings) -> TestClient:
    """Minimal app exposing an admin-gated and a per-user endpoint."""
    from app.auth.deps import get_db, require_admin, require_self_or_admin

    app = FastAPI()

    @app.get("/agg")
    def aggregate(_=pytest.importorskip("fastapi").Depends(require_admin)):
        return {"ok": True}

    @app.get("/user/{user_id}")
    def per_user(user_id: str, authorized: str = pytest.importorskip("fastapi").Depends(require_self_or_admin)):
        return {"user_id": authorized}

    def _db():
        db = db_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _db
    return TestClient(app)


@pytest.fixture()
def token_for(db_factory, monkeypatch):
    """Register a user and return their bearer token."""
    def _make(email: str, admin: bool = False) -> str:
        from app.auth.sessions import SessionService

        settings = _settings(session_max_days=30, refresh_token_expire_days=7)
        with db_factory() as db:
            user = AuthService(settings=settings).register(db, email, "correct-horse-battery-1")
            if admin:
                user.role, user.is_admin = "admin", True
                db.commit()
            # A token is only honoured while its server-side session is live.
            return SessionService(settings).create(db, user).access_token
    return _make


def _session_token(db, user) -> str:
    """Access token backed by a live server-side session (tokens without one are refused)."""
    from app.auth.sessions import SessionService

    return SessionService(_settings(session_max_days=30, refresh_token_expire_days=7)).create(db, user).access_token


def _patch_settings(monkeypatch, **overrides):
    settings = _settings(**overrides)
    for module in (
        "app.auth.deps", "app.api.analytics", "app.auth.security",
    ):
        try:
            monkeypatch.setattr(f"{module}.get_settings", lambda: settings, raising=False)
        except AttributeError:
            pass
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    return settings


def test_admin_token_grants_aggregate_access(db_factory, monkeypatch):
    _patch_settings(monkeypatch, analytics_admin_token="s3cret")
    client = _auth_app(db_factory, None)

    # Anonymous and wrong-token callers are both unauthenticated, so both get 401.
    assert client.get("/agg").status_code == 401
    assert client.get("/agg", headers={"X-Admin-Token": "wrong"}).status_code == 401
    assert client.get("/agg", headers={"X-Admin-Token": "s3cret"}).status_code == 200


def test_aggregate_access_requires_admin_when_no_token_is_configured(db_factory, monkeypatch):
    _patch_settings(monkeypatch, analytics_admin_token="")
    client = _auth_app(db_factory, None)
    # Anonymous callers are refused outright — there is no open fallback.
    assert client.get("/agg").status_code == 401


def test_admin_user_grants_aggregate_access(db_factory, monkeypatch, token_for):
    token = token_for("boss@x.com", admin=True)
    _patch_settings(monkeypatch, analytics_admin_token="s3cret",
                    admin_email_set={"boss@x.com"})
    client = _auth_app(db_factory, None)

    assert client.get("/agg", headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_normal_user_cannot_read_aggregate_analytics(db_factory, monkeypatch, token_for):
    token = token_for("peon@x.com")
    _patch_settings(monkeypatch, analytics_admin_token="s3cret")
    client = _auth_app(db_factory, None)

    assert client.get("/agg", headers={"Authorization": f"Bearer {token}"}).status_code == 403


def test_user_can_read_own_analytics_but_not_another_users(db_factory, monkeypatch):
    settings = _settings()
    with db_factory() as db:
        mine = AuthService(settings=settings).register(db, "me@x.com", "correct-horse-battery-1")
        theirs = AuthService(settings=settings).register(db, "them@x.com", "correct-horse-battery-1")
        token = _session_token(db, mine)

    _patch_settings(monkeypatch, analytics_admin_token="s3cret")
    client = _auth_app(db_factory, None)
    headers = {"Authorization": f"Bearer {token}"}

    assert client.get(f"/user/{mine.user_id}", headers=headers).status_code == 200
    # The whole point of require_self_or_admin.
    assert client.get(f"/user/{theirs.user_id}", headers=headers).status_code == 403


def test_admin_can_read_any_users_analytics(db_factory, monkeypatch):
    settings = _settings()
    with db_factory() as db:
        boss = AuthService(settings=settings).register(db, "boss@x.com", "correct-horse-battery-1")
        boss.role, boss.is_admin = "super_admin", True
        db.commit()
        other = AuthService(settings=settings).register(db, "other@x.com", "correct-horse-battery-1")
        token = _session_token(db, boss)

    _patch_settings(monkeypatch, analytics_admin_token="s3cret",
                    admin_email_set={"boss@x.com"})
    client = _auth_app(db_factory, None)

    response = client.get(
        f"/user/{other.user_id}", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 200


# ─── Helpers ─────────────────────────────────────────────────────────────────


def _now() -> datetime:
    return datetime.now(UTC)


def _ago(days: float) -> datetime:
    return _now() - timedelta(days=days)


def _seed_requests(tracker, specs: list[tuple[str, str, int]]) -> None:
    for i, (endpoint, method, status) in enumerate(specs):
        tracker.track_request(
            request_id=f"seed_{i}", endpoint=endpoint, method=method,
            status_code=status, latency_ms=float(10 + i), user_id=None,
            session_id="seed_session", trace_id=None,
            is_meaningful=method != "GET",
        )
