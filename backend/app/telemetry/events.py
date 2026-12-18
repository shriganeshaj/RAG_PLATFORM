"""
The telemetry vocabulary: event types, error categories, features — and the
sanitizer every payload passes through.

Everything is an enum rather than a free string so a typo becomes an import
error instead of a silently-separate bucket in the dashboard six weeks later.

Two mappings matter for analytics correctness:

  EVENT_FEATURE     which product feature an event counts towards (§11)
  MEANINGFUL_EVENTS which events count as "active usage" (§2) — the spec
                    explicitly excludes page loads, so browsing is not activity
"""
from __future__ import annotations

import re
from enum import Enum
from typing import Any, Optional


class EventType(str, Enum):
    # Identity / session
    USER_LOGIN = "USER_LOGIN"
    USER_LOGOUT = "USER_LOGOUT"
    SESSION_STARTED = "SESSION_STARTED"
    SESSION_ENDED = "SESSION_ENDED"

    # Chat
    CHAT_STARTED = "CHAT_STARTED"
    CHAT_MESSAGE_SENT = "CHAT_MESSAGE_SENT"
    CHAT_COMPLETED = "CHAT_COMPLETED"
    CHAT_FAILED = "CHAT_FAILED"

    # Query / search
    QUERY_SUBMITTED = "QUERY_SUBMITTED"
    SEARCH_PERFORMED = "SEARCH_PERFORMED"

    # Documents
    DOCUMENT_UPLOADED = "DOCUMENT_UPLOADED"
    DOCUMENT_PROCESSED = "DOCUMENT_PROCESSED"
    DOCUMENT_DELETED = "DOCUMENT_DELETED"
    DOCUMENT_DUPLICATE_DETECTED = "DOCUMENT_DUPLICATE_DETECTED"

    # Feedback
    FEEDBACK_SUBMITTED = "FEEDBACK_SUBMITTED"

    # Answer lifecycle
    ANSWER_GENERATED = "ANSWER_GENERATED"
    ANSWER_FAILED = "ANSWER_FAILED"

    # Guardrails: one event per non-allow decision (reason code only, never content)
    GUARDRAIL_DECISION = "GUARDRAIL_DECISION"


class ErrorCategory(str, Enum):
    AUTH_ERROR = "AUTH_ERROR"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    DATABASE_ERROR = "DATABASE_ERROR"
    VECTOR_DB_ERROR = "VECTOR_DB_ERROR"
    EMBEDDING_ERROR = "EMBEDDING_ERROR"
    LLM_ERROR = "LLM_ERROR"
    LLM_TIMEOUT = "LLM_TIMEOUT"
    RATE_LIMIT = "RATE_LIMIT"
    RETRIEVAL_ERROR = "RETRIEVAL_ERROR"
    RERANKER_ERROR = "RERANKER_ERROR"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class Severity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class Feature(str, Enum):
    CHAT = "chat"
    SEARCH = "search"
    DOCUMENT_UPLOAD = "document_upload"
    DOCUMENT_PROCESSING = "document_processing"
    DOCUMENT_DELETION = "document_deletion"
    FEEDBACK = "feedback"
    SUMMARIZATION = "summarization"
    EVALUATION = "evaluation"


# Which feature an event counts towards. Events absent from this map (login,
# session lifecycle) are not features and are excluded from feature analytics.
EVENT_FEATURE: dict[EventType, Feature] = {
    EventType.CHAT_STARTED: Feature.CHAT,
    EventType.CHAT_MESSAGE_SENT: Feature.CHAT,
    EventType.CHAT_COMPLETED: Feature.CHAT,
    EventType.CHAT_FAILED: Feature.CHAT,
    EventType.ANSWER_GENERATED: Feature.CHAT,
    EventType.ANSWER_FAILED: Feature.CHAT,
    EventType.QUERY_SUBMITTED: Feature.SEARCH,
    EventType.SEARCH_PERFORMED: Feature.SEARCH,
    EventType.DOCUMENT_UPLOADED: Feature.DOCUMENT_UPLOAD,
    EventType.DOCUMENT_PROCESSED: Feature.DOCUMENT_PROCESSING,
    EventType.DOCUMENT_DELETED: Feature.DOCUMENT_DELETION,
    EventType.DOCUMENT_DUPLICATE_DETECTED: Feature.DOCUMENT_UPLOAD,
    EventType.FEEDBACK_SUBMITTED: Feature.FEEDBACK,
}

# "An active user performs at least one MEANINGFUL application action" (§2).
# Logging in and opening pages are not meaningful; asking a question, uploading a
# document or giving feedback are.
MEANINGFUL_EVENTS: frozenset[EventType] = frozenset({
    EventType.CHAT_STARTED,
    EventType.CHAT_MESSAGE_SENT,
    EventType.CHAT_COMPLETED,
    EventType.QUERY_SUBMITTED,
    EventType.SEARCH_PERFORMED,
    EventType.DOCUMENT_UPLOADED,
    EventType.DOCUMENT_DELETED,
    EventType.DOCUMENT_DUPLICATE_DETECTED,
    EventType.FEEDBACK_SUBMITTED,
    EventType.ANSWER_GENERATED,
})

# Exception type name -> category, for automatic classification of an unhandled
# error. Checked against the exception's class name and its bases, so a subclass
# of httpx.TimeoutException still lands in LLM_TIMEOUT.
_EXCEPTION_CATEGORY: dict[str, ErrorCategory] = {
    "RequestValidationError": ErrorCategory.VALIDATION_ERROR,
    "ValidationError": ErrorCategory.VALIDATION_ERROR,
    "ValueError": ErrorCategory.VALIDATION_ERROR,
    "OperationalError": ErrorCategory.DATABASE_ERROR,
    "IntegrityError": ErrorCategory.DATABASE_ERROR,
    "SQLAlchemyError": ErrorCategory.DATABASE_ERROR,
    "DatabaseError": ErrorCategory.DATABASE_ERROR,
    "ConnectTimeout": ErrorCategory.LLM_TIMEOUT,
    "ReadTimeout": ErrorCategory.LLM_TIMEOUT,
    "TimeoutException": ErrorCategory.LLM_TIMEOUT,
    "PoolTimeout": ErrorCategory.LLM_TIMEOUT,
    "HTTPStatusError": ErrorCategory.LLM_ERROR,
    "TransportError": ErrorCategory.LLM_ERROR,
    "ConnectError": ErrorCategory.LLM_ERROR,
}


def classify_exception(exc: BaseException) -> ErrorCategory:
    """Best-effort category for an unhandled exception."""
    for klass in type(exc).__mro__:
        category = _EXCEPTION_CATEGORY.get(klass.__name__)
        if category is not None:
            return category
    return ErrorCategory.INTERNAL_ERROR


def category_for_status(status_code: int) -> ErrorCategory:
    """Category implied by an HTTP status, for failures that never raised."""
    if status_code == 401 or status_code == 403:
        return ErrorCategory.AUTH_ERROR
    if status_code == 422 or status_code == 400:
        return ErrorCategory.VALIDATION_ERROR
    if status_code == 429:
        return ErrorCategory.RATE_LIMIT
    if status_code == 504 or status_code == 408:
        return ErrorCategory.LLM_TIMEOUT
    return ErrorCategory.INTERNAL_ERROR


def severity_for_status(status_code: int) -> Severity:
    if status_code >= 500:
        return Severity.ERROR
    if status_code == 429:
        return Severity.WARNING
    return Severity.WARNING


# ─── Sanitization ────────────────────────────────────────────────────────────
# §16: never store passwords, API keys, tokens or secrets. The risk is not that
# we deliberately log them — it is that they arrive incidentally, inside an
# exception message or an echoed request field. So redaction happens on the way
# in, at the single choke point every payload passes through, rather than being
# left to each call site to remember.

_SENSITIVE_KEY = re.compile(
    r"(?i)(pass(word|wd)?|secret|token|api[_-]?key|authorization|auth|credential"
    r"|cookie|session[_-]?key|private[_-]?key|bearer|signature|otp|pin)"
)

_REDACTED = "[REDACTED]"

# Values that look like credentials regardless of the key they arrived under.
_SECRET_VALUE_PATTERNS = [
    # Bearer/authorization headers echoed into a message.
    re.compile(r"(?i)bearer\s+[A-Za-z0-9\-._~+/]{8,}=*"),
    # JWTs (three base64url segments).
    re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b"),
    # Common vendor key prefixes.
    re.compile(r"\b(sk|pk|rk|api|key)[-_][A-Za-z0-9]{16,}\b"),
    # key=value / key: value where the key looks sensitive.
    re.compile(
        r"(?i)\b(pass(word|wd)?|secret|token|api[_-]?key|authorization|credential)"
        r"\b\s*[:=]\s*[\"']?[^\s\"',;)}\]]+"
    ),
]

MAX_MESSAGE_CHARS = 500
MAX_EVENT_DATA_CHARS = 2000
_MAX_DEPTH = 4


def sanitize_text(text: Optional[str], limit: int = MAX_MESSAGE_CHARS) -> str:
    """Redact credential-shaped substrings and truncate.

    Truncation is not only about storage: a long message is usually a stack trace
    or a dumped payload, which is exactly where a secret hides.
    """
    if not text:
        return ""
    cleaned = str(text)
    for pattern in _SECRET_VALUE_PATTERNS:
        cleaned = pattern.sub(_REDACTED, cleaned)
    cleaned = cleaned.replace("\r", " ").strip()
    if len(cleaned) > limit:
        cleaned = cleaned[: limit - 3] + "..."
    return cleaned


def sanitize_data(value: Any, _depth: int = 0) -> Any:
    """Recursively redact a structure destined for `event_data`.

    Keys are matched by name, so `{"api_key": "..."}` is redacted even when the
    value looks innocuous. Depth and length are bounded so a large accidental
    payload cannot become an unbounded row.
    """
    if _depth >= _MAX_DEPTH:
        return "[TRUNCATED]"

    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in list(value.items())[:50]:
            name = str(key)
            if _SENSITIVE_KEY.search(name):
                out[name] = _REDACTED
            else:
                out[name] = sanitize_data(item, _depth + 1)
        return out

    if isinstance(value, (list, tuple)):
        return [sanitize_data(v, _depth + 1) for v in list(value)[:50]]

    if isinstance(value, str):
        return sanitize_text(value, limit=300)

    if isinstance(value, (int, float, bool)) or value is None:
        return value

    # Anything exotic (a model, an exception, a numpy scalar) becomes a bounded
    # string rather than risking an unserializable row.
    return sanitize_text(repr(value), limit=200)
