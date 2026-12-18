"""
TelemetryMiddleware — automatic per-request instrumentation (§1).

Installed once, it gives every endpoint (existing and future) a request_id,
identity binding, latency measurement, status capture and error classification,
so no route handler has to be instrumented by hand.

Placement matters: this is added LAST in main.py, which in Starlette makes it the
OUTERMOST layer. That is deliberate — a rate-limit rejection or an exception
raised inside another middleware still gets recorded. Anything installed outside
it would be invisible to analytics.

Two properties are non-negotiable:

  - It never changes the response a client receives, except to add correlation
    headers. An exception is recorded and then re-raised unchanged, so FastAPI's
    own error handling is untouched.
  - It never fails a request. Every telemetry call is wrapped; a broken
    telemetry layer degrades to "no data", never to a 500.
"""
from __future__ import annotations

import time
from typing import Optional

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp

from app.core.logger import get_logger
from app.telemetry import context as ctx
from app.telemetry.events import (
    EventType,
    Severity,
    category_for_status,
    severity_for_status,
)
from app.telemetry.tracker import TelemetryTracker, get_tracker

logger = get_logger(__name__)

SESSION_COOKIE = "rag_session_id"
REQUEST_ID_HEADER = "X-Request-Id"
TRACE_ID_HEADER = "X-Trace-Id"

# Paths excluded from telemetry entirely: health probes and progress polling fire
# every couple of seconds and would swamp request analytics, and the analytics
# endpoints themselves would otherwise make every dashboard refresh look like
# user traffic.
_EXCLUDED_PREFIXES = (
    "/api/health", "/api/analytics", "/api/progress",
    "/docs", "/redoc", "/openapi.json",
)

# §2: "Do not count simple page loads as active usage." A read is browsing; a
# write is doing something. Reads that are genuinely meaningful actions
# (summarize, which runs a full map-reduce over a document) are listed
# explicitly.
_MEANINGFUL_READ_PATHS = ("/api/summarize",)


class TelemetryMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, tracker: Optional[TelemetryTracker] = None):
        super().__init__(app)
        self._tracker = tracker

    @property
    def tracker(self) -> TelemetryTracker:
        return self._tracker or get_tracker()

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if any(path.startswith(prefix) for prefix in _EXCLUDED_PREFIXES):
            return await call_next(request)

        request_id = ctx.new_request_id()
        session_id, session_is_new = self._resolve_session(request)
        user_id = self._resolve_user(request)

        # Bind ambient context so any code in this request can emit events
        # without being passed identity.
        ctx.bind(
            request_id=request_id, session_id=session_id, endpoint=path,
            user_id=user_id or "",
        )
        # bind() ignores None, so an anonymous caller needs an explicit reset —
        # otherwise a recycled context could leak the previous user's id.
        ctx.set_user_id(user_id)
        ctx.new_trace_holder()
        ctx.set_trace_id(None)

        # Make the id available to route handlers (e.g. the feedback endpoint).
        request.state.request_id = request_id
        request.state.session_id = session_id

        if session_is_new:
            self._safe(lambda: self.tracker.track_event(
                EventType.SESSION_STARTED, {"entry_endpoint": path},
                user_id=user_id, session_id=session_id, request_id=request_id,
            ))

        started = time.perf_counter()
        status_code = 500
        response: Optional[Response] = None

        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        except Exception as exc:
            # Record, then re-raise untouched so FastAPI's handlers still run and
            # the client sees exactly the response it would have without
            # telemetry installed.
            self._safe(lambda: self.tracker.track_exception(
                exc, endpoint=path, severity=Severity.ERROR
            ))
            # The pipeline died mid-request: record the stages it got through and the one that failed.
            self._safe(lambda: self._abort_unfinished(ctx.get_trace_id(), type(exc).__name__))
            raise
        finally:
            latency_ms = (time.perf_counter() - started) * 1000.0
            trace_id = ctx.get_trace_id()

            self._safe(lambda: self.tracker.track_request(
                request_id=request_id,
                endpoint=self._route_template(request, path),
                method=request.method,
                status_code=status_code,
                latency_ms=latency_ms,
                user_id=ctx.get_user_id(),
                session_id=session_id,
                trace_id=trace_id,
                is_meaningful=self._is_meaningful(request, path, status_code),
            ))

            # A 5xx that did not raise (a handled HTTPException) can leave the trace open too.
            # A 2xx/4xx is NOT touched: async-mode answers are finalised after the response.
            if status_code >= 500:
                self._safe(lambda: self._abort_unfinished(trace_id, f"http_{status_code}"))

            # A failing status that never raised (a 4xx from a route, a 429 from
            # the rate limiter) still belongs in error telemetry.
            if status_code >= 400:
                self._safe(lambda: self.tracker.track_error(
                    category_for_status(status_code),
                    f"HTTP {status_code} on {request.method} {path}",
                    error_code=str(status_code),
                    severity=severity_for_status(status_code),
                    endpoint=path,
                    request_id=request_id,
                    trace_id=trace_id,
                ))

            if response is not None:
                self._decorate(response, request_id, trace_id, session_id, session_is_new)

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _abort_unfinished(trace_id: Optional[str], reason: str) -> None:
        """Close a trace whose request failed before it was finalised (see ObservabilityService.abort_trace).
        Never constructs the service: a request that failed before any trace existed has nothing to abort."""
        if not trace_id:
            return
        from app.services.observability import observability_service as obs

        service = getattr(obs, "_observability_service", None)
        if service is not None:
            service.abort_trace(trace_id, reason)

    @staticmethod
    def _route_template(request: Request, path: str) -> str:
        """Prefer the ROUTE PATTERN over the concrete path.

        `/api/documents/{document_id}` rather than `/api/documents/doc_abc123`.
        Without this, endpoint analytics would shatter into one bucket per id —
        making "requests by endpoint" and "slowest endpoint" useless — and the
        endpoint column would carry identifiers it has no reason to store.
        """
        route = request.scope.get("route")
        template = getattr(route, "path", None)
        return template or path

    def _resolve_session(self, request: Request) -> tuple[str, bool]:
        """Session id from the cookie, minting one when absent."""
        existing = request.cookies.get(SESSION_COOKIE)
        if existing and 8 <= len(existing) <= 64:
            return existing, False
        return ctx.new_session_id(), True

    @staticmethod
    def _resolve_user(request: Request) -> Optional[str]:
        """Identify the caller from the bearer token, if any.

        Decoded here rather than via a route dependency because middleware runs
        before dependency resolution, and because telemetry has to attribute
        requests on endpoints that declare no auth dependency at all. Failure is
        always "anonymous", never an error — this must not become an
        authentication check.
        """
        try:
            from app.auth.security import bearer_token, decode_access_token
            from app.core.config import get_settings

            settings = get_settings()
            if not settings.auth_usable:
                return None
            token = bearer_token(request.headers.get("authorization"))
            if not token:
                # The browser app authenticates with an HttpOnly cookie.
                token = request.cookies.get("rag_session")
            if not token:
                return None
            claims = decode_access_token(token, settings.jwt_secret, settings.jwt_algorithm)
            if not claims:
                return None
            sub = claims.get("sub")
            return str(sub) if sub else None
        except Exception:  # noqa: BLE001
            logger.debug("Telemetry user resolution failed", exc_info=True)
            return None

    @staticmethod
    def _is_meaningful(request: Request, path: str, status_code: int) -> bool:
        """Whether this request counts as active usage (§2)."""
        if status_code >= 400:
            return False
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            return True
        return any(path.startswith(p) for p in _MEANINGFUL_READ_PATHS)

    def _decorate(
        self, response: Response, request_id: str, trace_id: Optional[str],
        session_id: str, session_is_new: bool,
    ) -> None:
        """Attach correlation headers and persist the session cookie.

        Returning the request_id is what lets a client submit feedback against a
        specific answer, and lets a user quote an id in a bug report that an
        operator can find in the dashboard.
        """
        try:
            response.headers[REQUEST_ID_HEADER] = request_id
            if trace_id:
                response.headers[TRACE_ID_HEADER] = trace_id
            if session_is_new:
                from app.core.config import get_settings

                settings = get_settings()
                response.set_cookie(
                    SESSION_COOKIE, session_id,
                    max_age=settings.session_idle_timeout_minutes * 60,
                    httponly=True,      # not readable by scripts
                    samesite="lax",
                    # A session id is not a credential, but in production it
                    # should still not travel in cleartext.
                    secure=settings.is_production,
                )
        except Exception:  # noqa: BLE001
            logger.debug("Telemetry response decoration failed", exc_info=True)

    @staticmethod
    def _safe(fn) -> None:
        """Run a telemetry call, swallowing anything it raises.

        This is the guarantee that telemetry failure cannot fail the request
        (§17). The tracker is already defensive; this is the second layer, so a
        bug in the tracker itself is still contained.
        """
        try:
            fn()
        except Exception:  # noqa: BLE001
            logger.debug("Telemetry call failed and was ignored", exc_info=True)
