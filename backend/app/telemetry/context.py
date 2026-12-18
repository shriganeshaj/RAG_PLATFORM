"""
Ambient per-request telemetry context.

Without this, emitting an event from deep inside the RAG pipeline would mean
threading request_id/trace_id/user_id/session_id through every service
signature — which is exactly the "scattered logging logic" the spec forbids, and
which would couple retrieval and generation to the telemetry layer.

`contextvars` gives each request its own values with no globals and no locking.
Starlette copies the context into the threadpool it runs sync endpoints on, and
into BackgroundTasks, so a `track_event()` call from a sync route handler or a
background evaluation still sees the right request.

Everything degrades to None rather than raising: an event emitted outside any
request (a startup task, a script, a test) is still recorded, just unattributed.
"""
from __future__ import annotations

import contextvars
import uuid
from dataclasses import dataclass
from typing import Optional

_request_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "telemetry_request_id", default=None
)
_trace_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "telemetry_trace_id", default=None
)
_user_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "telemetry_user_id", default=None
)
_session_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "telemetry_session_id", default=None
)
_endpoint: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "telemetry_endpoint", default=None
)
# A ContextVar set inside the request handler is NOT visible to the middleware that wraps it: Starlette runs
# a BaseHTTPMiddleware's downstream app in a separate task, and sync handlers run in a threadpool with a
# COPY of the context, so a plain `_trace_id.set(...)` there dies with that copy. (Measured on this
# deployment: 274 of 274 stored chat requests had a NULL trace_id for exactly this reason.) A mutable
# holder created by the middleware BEFORE the downstream app starts is shared by reference with every
# copy of the context, so a write made anywhere downstream is readable by the middleware afterwards.
_trace_holder: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "telemetry_trace_holder", default=None
)


@dataclass(frozen=True)
class TelemetryContext:
    request_id: Optional[str] = None
    trace_id: Optional[str] = None
    user_id: Optional[str] = None
    session_id: Optional[str] = None
    endpoint: Optional[str] = None


def new_request_id() -> str:
    return f"req_{uuid.uuid4().hex[:16]}"


def new_session_id() -> str:
    return f"ses_{uuid.uuid4().hex[:16]}"


def new_event_id() -> str:
    return f"evt_{uuid.uuid4().hex[:16]}"


def new_error_id() -> str:
    return f"err_{uuid.uuid4().hex[:16]}"


def new_feedback_id() -> str:
    return f"fb_{uuid.uuid4().hex[:16]}"


def bind(
    request_id: Optional[str] = None,
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
    endpoint: Optional[str] = None,
) -> None:
    """Set the context for the current request. Called once by the middleware."""
    if request_id is not None:
        _request_id.set(request_id)
    if user_id is not None:
        _user_id.set(user_id)
    if session_id is not None:
        _session_id.set(session_id)
    if endpoint is not None:
        _endpoint.set(endpoint)


def set_trace_id(trace_id: Optional[str]) -> None:
    """Attach the RAG trace_id once the pipeline has minted one.

    This is the join key to Langfuse: application telemetry and the detailed
    LLM/RAG trace share it, which is what makes dashboard drill-down into
    Langfuse possible without duplicating any of Langfuse's data.
    """
    _trace_id.set(trace_id)
    holder = _trace_holder.get()
    if holder is not None:
        holder["trace_id"] = trace_id


def new_trace_holder() -> None:
    """Called once per request by the middleware, before the downstream app starts."""
    _trace_holder.set({"trace_id": None})


def set_user_id(user_id: Optional[str]) -> None:
    """Attribute the in-flight request to a user.

    Needed by login: the caller is anonymous when the request arrives and
    identified only after the credentials are checked, so the middleware's
    initial binding has to be corrected mid-request.
    """
    _user_id.set(user_id)


def get_request_id() -> Optional[str]:
    return _request_id.get()


def get_trace_id() -> Optional[str]:
    value = _trace_id.get()
    if value:
        return value
    holder = _trace_holder.get()
    return holder.get("trace_id") if holder else None


def get_user_id() -> Optional[str]:
    return _user_id.get()


def get_session_id() -> Optional[str]:
    return _session_id.get()


def get_endpoint() -> Optional[str]:
    return _endpoint.get()


def current() -> TelemetryContext:
    return TelemetryContext(
        request_id=_request_id.get(),
        trace_id=get_trace_id(),
        user_id=_user_id.get(),
        session_id=_session_id.get(),
        endpoint=_endpoint.get(),
    )


def clear() -> None:
    """Reset every value. Used by tests; not needed per-request, because each
    request runs in its own copied context."""
    for var in (_request_id, _trace_id, _user_id, _session_id, _endpoint, _trace_holder):
        var.set(None)
