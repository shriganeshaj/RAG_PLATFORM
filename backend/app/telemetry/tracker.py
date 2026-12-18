"""
TelemetryTracker — the one write path for all application telemetry.

Everything the spec asks for about performance (§17) comes down to one rule:
**the request thread never touches the telemetry database.** Call sites only
append a small dict to a bounded in-memory queue (sub-microsecond), and a single
background worker batches those into inserts.

That gives, by construction:

  - telemetry overhead far under the 10ms budget on the request path
  - asynchronous processing, batched writes
  - failure isolation: the worker catches everything, so a telemetry outage
    cannot surface as a user-visible error
  - graceful degradation under load: a full queue DROPS records and counts the
    drops, rather than applying backpressure to real traffic

The queue is the deliberate trade: if the process is killed, records still in it
are lost. That is the right call for analytics — losing the last second of
metrics is invisible, whereas blocking a user's request to fsync a metric is not.

Sessions are the one thing that cannot be pure append: duration and counts only
exist as a session accumulates, so the worker upserts those rows and separately
closes sessions that have gone idle.
"""
from __future__ import annotations

import json
import queue
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import func, select, update

from app.auth.models import User, utcnow
from app.core.logger import get_logger
from app.telemetry import context as ctx
from app.telemetry.events import (
    EVENT_FEATURE,
    MEANINGFUL_EVENTS,
    ErrorCategory,
    EventType,
    Severity,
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
    TelemetryUsage,
)

logger = get_logger(__name__)

# Record kinds on the internal queue.
_REQUEST = "request"
_EVENT = "event"
_ERROR = "error"
_FEEDBACK = "feedback"
_USAGE = "usage"
_DIAG = "diag"


class TelemetryTracker:
    def __init__(self, settings=None, session_factory=None):
        from app.core.config import get_settings

        self.settings = settings or get_settings()
        self._session_factory = session_factory
        self._queue: queue.Queue = queue.Queue(maxsize=self.settings.telemetry_queue_size)
        self._worker: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._started = False
        self._lock = threading.Lock()

        # Self-observability. Telemetry that silently stops working is worse than
        # no telemetry, so the layer reports on itself via /api/analytics/health.
        self.dropped_count = 0
        self.written_count = 0
        self.failed_flushes = 0
        self._last_error: Optional[str] = None

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._stop.clear()
            self._worker = threading.Thread(
                target=self._run, name="telemetry-writer", daemon=True
            )
            self._worker.start()
            self._started = True
        logger.info(
            "Telemetry writer started (queue=%d, batch=%d, flush=%.1fs).",
            self.settings.telemetry_queue_size, self.settings.telemetry_batch_size,
            self.settings.telemetry_flush_interval,
        )

    def stop(self, timeout: float = 5.0) -> None:
        """Drain and stop. Called on app shutdown so a short-lived process does
        not lose its final batch."""
        with self._lock:
            if not self._started:
                return
            self._stop.set()
        if self._worker is not None:
            self._worker.join(timeout=timeout)
        self._drain_once()
        with self._lock:
            self._started = False
        logger.info(
            "Telemetry writer stopped (written=%d, dropped=%d, failed_flushes=%d).",
            self.written_count, self.dropped_count, self.failed_flushes,
        )

    # -- public API (called from the request path) --------------------------

    def track_request(
        self, *, request_id: str, endpoint: str, method: str, status_code: int,
        latency_ms: float, user_id: Optional[str], session_id: Optional[str],
        trace_id: Optional[str], is_meaningful: bool,
    ) -> None:
        self._submit(_REQUEST, {
            "request_id": request_id,
            "trace_id": trace_id,
            "user_id": user_id,
            "session_id": session_id,
            "endpoint": endpoint[:255],
            "method": method[:10],
            "status_code": int(status_code),
            "latency_ms": round(float(latency_ms), 3),
            "environment": self.settings.environment[:32],
            "app_version": self.settings.app_version[:32],
            "is_meaningful": bool(is_meaningful),
            "timestamp": utcnow(),
        })

    def track_event(
        self, event_type: EventType, data: Optional[dict[str, Any]] = None,
        *, user_id: Optional[str] = None, session_id: Optional[str] = None,
        request_id: Optional[str] = None, trace_id: Optional[str] = None,
    ) -> None:
        """Record a product event.

        Identity defaults to the ambient request context, so a call site deep in
        the pipeline needs to pass nothing but the event type and a few numbers.
        """
        feature = EVENT_FEATURE.get(event_type)
        payload = sanitize_data(data or {})
        self._submit(_EVENT, {
            "event_id": ctx.new_event_id(),
            "request_id": request_id or ctx.get_request_id(),
            "trace_id": trace_id or ctx.get_trace_id(),
            "user_id": user_id or ctx.get_user_id(),
            "session_id": session_id or ctx.get_session_id(),
            "event_type": event_type.value,
            "feature": feature.value if feature else None,
            "event_data": _dump_json(payload),
            "timestamp": utcnow(),
            # Consumed by the worker to maintain session counters / last-active;
            # not a column.
            "_meaningful": event_type in MEANINGFUL_EVENTS,
            "_is_chat": event_type
            in (EventType.CHAT_COMPLETED, EventType.CHAT_STARTED),
        })

    def track_error(
        self, error_type: ErrorCategory, message: str, *,
        error_code: str = "", severity: Severity = Severity.ERROR,
        endpoint: Optional[str] = None, user_id: Optional[str] = None,
        request_id: Optional[str] = None, trace_id: Optional[str] = None,
    ) -> None:
        self._submit(_ERROR, {
            "error_id": ctx.new_error_id(),
            "request_id": request_id or ctx.get_request_id(),
            "trace_id": trace_id or ctx.get_trace_id(),
            "user_id": user_id or ctx.get_user_id(),
            "endpoint": (endpoint or ctx.get_endpoint() or "")[:255],
            "error_code": str(error_code)[:64],
            "error_type": error_type.value,
            "severity": severity.value,
            "sanitized_message": sanitize_text(message),
            "timestamp": utcnow(),
        })

    def track_exception(
        self, exc: BaseException, *, endpoint: Optional[str] = None,
        error_code: str = "", severity: Severity = Severity.ERROR,
    ) -> None:
        """Classify and record an exception. Stores the type and a sanitized
        message — never a stack trace, which is where a credential held in a
        local variable would leak."""
        self.track_error(
            classify_exception(exc),
            f"{type(exc).__name__}: {exc}",
            error_code=error_code or type(exc).__name__,
            severity=severity,
            endpoint=endpoint,
        )

    def track_usage(
        self, *, model: str, input_tokens: int, output_tokens: int, latency_ms: float,
        compression_ratio: Optional[float] = None, tokens_saved: Optional[int] = None,
        user_id: Optional[str] = None, session_id: Optional[str] = None,
        request_id: Optional[str] = None, trace_id: Optional[str] = None,
    ) -> None:
        """Record one LLM generation call's token counts and latency.

        Identity defaults to the ambient request context, same as track_event —
        a call site deep in generation needs to pass nothing but the numbers.
        """
        self._submit(_USAGE, {
            "request_id": request_id or ctx.get_request_id(),
            "trace_id": trace_id or ctx.get_trace_id(),
            "user_id": user_id or ctx.get_user_id(),
            "session_id": session_id or ctx.get_session_id(),
            "model": str(model)[:64],
            "input_tokens": max(0, int(input_tokens)),
            "output_tokens": max(0, int(output_tokens)),
            "latency_ms": round(float(latency_ms), 3),
            "compression_ratio": (
                round(float(compression_ratio), 4) if compression_ratio is not None else None
            ),
            "tokens_saved": int(tokens_saved) if tokens_saved is not None else None,
            "timestamp": utcnow(),
        })

    def track_diagnostic(self, payload: dict) -> None:
        """Queue one trace's stage records (app.diagnostics). Same guarantees as every other
        track_* call: never blocks, never raises, a full queue drops and counts."""
        self._submit(_DIAG, payload)

    def track_feedback(
        self, *, rating: int, feedback: str = "", request_id: Optional[str] = None,
        trace_id: Optional[str] = None, user_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> str:
        feedback_id = ctx.new_feedback_id()
        self._submit(_FEEDBACK, {
            "feedback_id": feedback_id,
            "request_id": request_id or ctx.get_request_id(),
            "trace_id": trace_id or ctx.get_trace_id(),
            "user_id": user_id or ctx.get_user_id(),
            "session_id": session_id or ctx.get_session_id(),
            "rating": int(rating),
            "is_positive": int(rating) > 0,
            "feedback": sanitize_text(feedback, limit=2000),
            "timestamp": utcnow(),
        })
        self.track_event(
            EventType.FEEDBACK_SUBMITTED,
            {"rating": int(rating), "has_text": bool(feedback)},
            request_id=request_id, trace_id=trace_id,
            user_id=user_id, session_id=session_id,
        )
        return feedback_id

    def stats(self) -> dict[str, Any]:
        """Health of the telemetry layer itself."""
        return {
            "enabled": self.settings.telemetry_enabled,
            "running": self._started,
            "queue_depth": self._queue.qsize(),
            "queue_capacity": self.settings.telemetry_queue_size,
            "written": self.written_count,
            "dropped": self.dropped_count,
            "failed_flushes": self.failed_flushes,
            "last_error": self._last_error,
        }

    # -- internals ---------------------------------------------------------

    def _submit(self, kind: str, record: dict) -> None:
        """Hand a record to the writer. Never blocks, never raises.

        This is the function that guarantees §17: it is called on the request
        path, so every failure mode here is a drop-and-count, not an exception.
        """
        if not self.settings.telemetry_enabled:
            return
        if not self._started:
            # Telemetry not running (disabled mid-flight, or a unit test that
            # never started the worker). Dropping is correct and silent-by-count.
            self.dropped_count += 1
            return
        try:
            self._queue.put_nowait((kind, record))
        except queue.Full:
            self.dropped_count += 1
            # Logged at most occasionally: under sustained overload this would
            # otherwise become its own performance problem.
            if self.dropped_count % 500 == 1:
                logger.warning(
                    "Telemetry queue full; dropped %d record(s) so far. "
                    "Raise TELEMETRY_QUEUE_SIZE or investigate writer stalls.",
                    self.dropped_count,
                )
        except Exception:  # noqa: BLE001 — the request path must never see this
            self.dropped_count += 1
            logger.debug("Telemetry submit failed", exc_info=True)

    def _run(self) -> None:
        """Worker loop: batch by size or by time, whichever comes first."""
        interval = self.settings.telemetry_flush_interval
        batch_size = self.settings.telemetry_batch_size
        buffer: list[tuple[str, dict]] = []
        last_flush = time.monotonic()
        last_reap = time.monotonic()

        while not self._stop.is_set():
            timeout = max(0.05, interval - (time.monotonic() - last_flush))
            try:
                buffer.append(self._queue.get(timeout=timeout))
            except queue.Empty:
                pass

            now = time.monotonic()
            if buffer and (len(buffer) >= batch_size or (now - last_flush) >= interval):
                self._flush(buffer)
                buffer = []
                last_flush = now

            # Close idle sessions periodically. Cheap, indexed UPDATE.
            if now - last_reap >= 60.0:
                self._close_idle_sessions()
                last_reap = now

        if buffer:
            self._flush(buffer)

    def _drain_once(self) -> None:
        buffer: list[tuple[str, dict]] = []
        while True:
            try:
                buffer.append(self._queue.get_nowait())
            except queue.Empty:
                break
        if buffer:
            self._flush(buffer)

    def _flush(self, buffer: list[tuple[str, dict]]) -> None:
        """Write one batch. Swallows every failure — a telemetry write problem
        must not escalate anywhere."""
        try:
            self._write_batch(buffer)
            self.written_count += len(buffer)
        except Exception as exc:  # noqa: BLE001 — isolation is the whole point
            self.failed_flushes += 1
            self._last_error = f"{type(exc).__name__}: {exc}"[:300]
            # The batch is discarded rather than retried indefinitely: retrying
            # a poison batch forever would stall every subsequent record.
            logger.warning(
                "Telemetry flush failed, dropping %d record(s): %s",
                len(buffer), self._last_error, exc_info=True,
            )

    def _write_batch(self, buffer: list[tuple[str, dict]]) -> None:
        requests = [r for k, r in buffer if k == _REQUEST]
        events = [r for k, r in buffer if k == _EVENT]
        errors = [r for k, r in buffer if k == _ERROR]
        feedback = [r for k, r in buffer if k == _FEEDBACK]
        usage = [r for k, r in buffer if k == _USAGE]
        diags = [r for k, r in buffer if k == _DIAG]

        with self._session() as session:
            if requests:
                session.bulk_insert_mappings(TelemetryRequest, requests)
            if errors:
                session.bulk_insert_mappings(TelemetryError, errors)
            if feedback:
                session.bulk_insert_mappings(TelemetryFeedback, feedback)
            if usage:
                session.bulk_insert_mappings(TelemetryUsage, usage)
            if events:
                # Strip the worker-only hint keys before insert.
                session.bulk_insert_mappings(
                    TelemetryEvent,
                    [{k: v for k, v in e.items() if not k.startswith("_")} for e in events],
                )

            self._apply_sessions(session, requests, events)
            self._apply_last_active(session, requests, events)
            session.commit()

        if diags or any(r.get("trace_id") for r in requests):
            self._write_diagnostics(diags, requests)

    def _write_diagnostics(self, diags: list[dict], requests: list[dict]) -> None:
        """Stage records are written AFTER the batch above is committed, in their own transactions, so a
        diagnostics problem can never roll back the request/event/error rows of the same batch."""
        try:
            from app.diagnostics import store as diag_store

            with self._session() as session:
                if diags:
                    diag_store.write_batch(session, diags)
                diag_store.stamp_requests(session, requests)
        except Exception:  # noqa: BLE001
            self._last_error = "diagnostics write failed"
            logger.debug("Diagnostics write failed", exc_info=True)

    def _apply_sessions(
        self, session, requests: list[dict], events: list[dict]
    ) -> None:
        """Upsert session rows from this batch (§3).

        Aggregated per session in Python first so a session touched 200 times in
        one batch costs one UPDATE rather than 200.
        """
        rollup: dict[str, dict[str, Any]] = {}

        for record in requests:
            sid = record.get("session_id")
            if not sid:
                continue
            entry = rollup.setdefault(sid, {
                "user_id": None, "requests": 0, "chats": 0, "last": None, "first": None,
            })
            entry["requests"] += 1
            entry["user_id"] = entry["user_id"] or record.get("user_id")
            ts = record["timestamp"]
            entry["last"] = max(entry["last"], ts) if entry["last"] else ts
            entry["first"] = min(entry["first"], ts) if entry["first"] else ts

        for record in events:
            sid = record.get("session_id")
            if not sid:
                continue
            # SESSION_ENDED is emitted BY the idle sweep for the session it just
            # closed. Treating it as activity would reopen that session on the
            # next flush, which then goes idle, closes, emits again — an endless
            # loop that would leave every session permanently "active".
            if record["event_type"] == EventType.SESSION_ENDED.value:
                continue
            entry = rollup.setdefault(sid, {
                "user_id": None, "requests": 0, "chats": 0, "last": None, "first": None,
            })
            entry["user_id"] = entry["user_id"] or record.get("user_id")
            if record.get("_is_chat") and record["event_type"] == EventType.CHAT_COMPLETED.value:
                entry["chats"] += 1
            ts = record["timestamp"]
            entry["last"] = max(entry["last"], ts) if entry["last"] else ts
            entry["first"] = min(entry["first"], ts) if entry["first"] else ts

        if not rollup:
            return

        existing = {
            row.session_id: row
            for row in session.scalars(
                select(TelemetrySession).where(
                    TelemetrySession.session_id.in_(list(rollup.keys()))
                )
            )
        }

        for sid, entry in rollup.items():
            row = existing.get(sid)
            last = entry["last"] or utcnow()
            if row is None:
                started = entry["first"] or last
                session.add(TelemetrySession(
                    session_id=sid,
                    user_id=entry["user_id"],
                    started_at=started,
                    last_activity=last,
                    duration_seconds=max(0.0, (last - started).total_seconds()),
                    request_count=entry["requests"],
                    chat_count=entry["chats"],
                ))
            else:
                row.request_count += entry["requests"]
                row.chat_count += entry["chats"]
                # A session can outlive its anonymous phase: once the caller logs
                # in, attribute the whole session to them.
                if row.user_id is None and entry["user_id"]:
                    row.user_id = entry["user_id"]
                if last > _aware(row.last_activity):
                    row.last_activity = last
                row.duration_seconds = max(
                    0.0, (_aware(row.last_activity) - _aware(row.started_at)).total_seconds()
                )
                # Activity on a closed session reopens it rather than silently
                # accumulating into a session marked ended.
                if row.ended_at is not None:
                    row.ended_at = None

    def _apply_last_active(
        self, session, requests: list[dict], events: list[dict]
    ) -> None:
        """Stamp users' last-active time from MEANINGFUL activity only, so the
        value never reflects a mere page load (§2)."""
        latest: dict[str, datetime] = {}
        for record in requests:
            uid = record.get("user_id")
            if uid and record.get("is_meaningful"):
                ts = record["timestamp"]
                if uid not in latest or ts > latest[uid]:
                    latest[uid] = ts
        for record in events:
            uid = record.get("user_id")
            if uid and record.get("_meaningful"):
                ts = record["timestamp"]
                if uid not in latest or ts > latest[uid]:
                    latest[uid] = ts

        for uid, ts in latest.items():
            session.execute(
                update(User).where(User.user_id == uid).values(last_active_at=ts)
            )

    def _close_idle_sessions(self) -> None:
        """Mark sessions ended once they pass the idle timeout, so "active
        sessions" and average duration mean something."""
        try:
            cutoff = utcnow() - timedelta(minutes=self.settings.session_idle_timeout_minutes)
            with self._session() as session:
                stale = session.scalars(
                    select(TelemetrySession).where(
                        TelemetrySession.ended_at.is_(None),
                        TelemetrySession.last_activity < cutoff,
                    ).limit(1000)
                ).all()
                for row in stale:
                    row.ended_at = row.last_activity
                    row.duration_seconds = max(
                        0.0,
                        (_aware(row.last_activity) - _aware(row.started_at)).total_seconds(),
                    )
                if stale:
                    session.commit()
                    logger.debug("Closed %d idle session(s).", len(stale))
                    # SESSION_ENDED events are emitted here rather than by a
                    # request, because nothing arrives to mark the end of a
                    # session that simply stopped.
                    for row in stale:
                        self.track_event(
                            EventType.SESSION_ENDED,
                            {"duration_seconds": round(row.duration_seconds, 1),
                             "request_count": row.request_count,
                             "chat_count": row.chat_count},
                            user_id=row.user_id, session_id=row.session_id,
                        )
        except Exception:  # noqa: BLE001 — housekeeping must never kill the worker
            logger.debug("Idle-session sweep failed", exc_info=True)

    def _session(self):
        if self._session_factory is not None:
            return self._session_factory()
        from app.db.sql import session_scope

        return session_scope()


def _aware(value: datetime) -> datetime:
    """Treat a naive timestamp as UTC.

    SQLite discards timezone information, so a row written as aware reads back
    naive. Subtracting a naive from an aware datetime raises, which would turn a
    duration calculation into a failed flush.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _dump_json(payload: Any) -> Optional[str]:
    if not payload:
        return None
    try:
        text = json.dumps(payload, default=str, separators=(",", ":"))
    except (TypeError, ValueError):
        return None
    from app.telemetry.events import MAX_EVENT_DATA_CHARS

    return text[:MAX_EVENT_DATA_CHARS]


_tracker: Optional[TelemetryTracker] = None


def get_tracker() -> TelemetryTracker:
    global _tracker
    if _tracker is None:
        _tracker = TelemetryTracker()
    return _tracker


