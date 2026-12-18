"""What leaves the request path as stored or exported content.

By default the platform stores each question and answer in full in its trace
store and sends them to Langfuse, because that is what makes a bad answer
debuggable. For deployments where that is not acceptable (regulated data,
personal data) two switches narrow it:

  TRACE_REDACT=true             stored traces keep a hash and a length of every
                                question, answer and prompt, not the text.
  LANGFUSE_CAPTURE_CONTENT=false  Langfuse still receives the trace's shape,
                                timings and scores, but no question/answer/prompt
                                text.

Redaction is applied where content is WRITTEN (trace store, Langfuse), never to
the response the user receives. A redacted value is still useful: the same text
always yields the same short hash, so two traces of the same question can be
matched without either one containing it.
"""
from __future__ import annotations

import hashlib
from typing import Any

# Span-data keys that hold user or document text. Matched by name, at any depth,
# so a new span that follows the naming convention is covered without a code change.
CONTENT_KEYS = frozenset({
    "answer", "prompt", "query", "original", "corrected", "rewritten", "summary",
    "text", "snippet", "content", "context", "question",
})

# Keys that carry diagnostics rather than content. They are never digested (operators need them), but
# they are scrubbed of secrets: an exception message can echo a credential, a URL with a password, or
# a configured key, and span data is stored and exported.
SCRUB_KEYS = frozenset({"error", "reason", "detail", "message", "note", "exception", "traceback"})

REDACTED = "[redacted"
NOT_CAPTURED = "[not sent to Langfuse]"


def _digest(text: str) -> str:
    return f"{REDACTED} sha={hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]} len={len(text)}]"


def _scrub(text: str) -> str:
    """Secret-shaped strings never reach a trace or Langfuse, whatever TRACE_REDACT says: a credential
    in a stored prompt is a standing leak (traces are read by operators and exported)."""
    from app.core.config import get_settings
    from app.guardrails.output_guard import known_secret_values, scrub_secrets

    return scrub_secrets(text, _known_secrets(get_settings()))


_known_cache: dict[int, list] = {}


def _known_secrets(settings) -> list:
    key = id(settings)
    if key not in _known_cache:
        from app.guardrails.output_guard import known_secret_values

        _known_cache.clear()
        _known_cache[key] = known_secret_values(settings)
    return _known_cache[key]


def protect_text(text: str, settings) -> str:
    """Text as the trace store may hold it."""
    if text and getattr(settings, "trace_redact", False):
        return _digest(str(text))
    return _scrub(text) if isinstance(text, str) and text else text


def for_langfuse(text: str, settings) -> str:
    """Text as Langfuse may receive it."""
    if not text:
        return text
    if not getattr(settings, "langfuse_capture_content", True):
        return NOT_CAPTURED
    return protect_text(text, settings)


def _walk(value: Any, fn, scrub_fn=None) -> Any:
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in CONTENT_KEYS and isinstance(v, str):
                out[k] = fn(v)
            elif scrub_fn is not None and k in SCRUB_KEYS and isinstance(v, str):
                out[k] = scrub_fn(v)
            else:
                out[k] = _walk(v, fn, scrub_fn)
        return out
    if isinstance(value, (list, tuple)):
        return [_walk(v, fn, scrub_fn) for v in value]
    return value


def protect_span_data(data: dict, settings) -> dict:
    """Span data as the trace store may hold it (content keys redacted, or at least scrubbed of secrets)."""
    if not getattr(settings, "trace_redact", False):
        scrubbed = _walk(data, _scrub, _scrub)
        return data if scrubbed == data else scrubbed      # untouched content is returned as it came
    return _walk(data, _digest, _scrub)


def span_data_for_langfuse(data: dict, settings) -> dict:
    if not getattr(settings, "langfuse_capture_content", True):
        return _walk(data, lambda _v: NOT_CAPTURED)
    return protect_span_data(data, settings)
