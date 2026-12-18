"""
Resolving a model's real context window, rather than assuming one.

This module exists because of a bug measurement found: this deployment had
`LLM_CONTEXT_TOKENS` defaulting to 16385, while the endpoint it actually talks
to answers an oversized prompt with

    This model's maximum context length is 8192 tokens. However, you requested
    50 output tokens and your prompt contains at least 8143 input tokens ...

— i.e. the configured window was double the real one. Every request that
packed context against the configured number was building a prompt the server
would refuse. A hardcoded constant cannot notice that; a resolver can.

Resolution order, most authoritative first:

  1. An explicit operator override (LLM_CONTEXT_TOKENS with
     LLM_CONTEXT_AUTO_DETECT off). An operator who has measured their
     deployment outranks every heuristic below.
  2. A value LEARNED from the provider's own overflow error. This is the most
     trustworthy automatic source there is — the server stating its own limit —
     and recording it means the limit is discovered ONCE and then applied
     proactively, rather than rediscovered by failing every time. It is a
     supplement to proactive budgeting, never a substitute for it.
  3. A provider probe (`GET /v1/models` -> `max_model_len` / `context_length`).
     vLLM, Ollama and OpenAI expose this; the gateway in front of this
     particular deployment does not, which is exactly why it cannot be the only
     mechanism.
  4. A registry of published context windows, matched on the model id.
  5. The configured `llm_context_tokens` as a floor.

Everything is cached in-process with a TTL, so the probe costs one HTTP call
per model per TTL rather than one per request.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import Optional

import httpx

from app.core.logger import get_logger

logger = get_logger(__name__)

#: Published context windows, keyed by a substring of the model id. Ordered
#: longest-key-first at match time so "gpt-4o-mini" cannot be matched by
#: "gpt-4". Values are the TOTAL window (input + output).
MODEL_CONTEXT_WINDOWS: dict[str, int] = {
    # Anthropic
    "claude-opus-5": 200_000,
    "claude-sonnet-5": 200_000,
    "claude-haiku-4-5": 200_000,
    "claude-sonnet-4": 200_000,
    "claude-3-5-sonnet": 200_000,
    "claude-3-5-haiku": 200_000,
    "claude-3-opus": 200_000,
    "claude-": 200_000,
    # OpenAI
    "gpt-4o-mini": 128_000,
    "gpt-4o": 128_000,
    "gpt-4-turbo": 128_000,
    "gpt-4": 8_192,
    "gpt-3.5-turbo": 16_385,
    # Open-weight families commonly self-hosted behind an OpenAI-compatible API
    "gemma-3": 128_000,
    "gemma-2": 8_192,
    "gemma": 8_192,
    "llama-3.1": 128_000,
    "llama-3": 8_192,
    "mistral-7b": 32_768,
    "mixtral": 32_768,
    "qwen2.5": 32_768,
    "qwen": 32_768,
    "phi-3": 128_000,
}

#: The provider's own words. Matches the OpenAI-compatible shape that vLLM,
#: llama.cpp, OpenAI and this deployment's gateway all emit.
_LIMIT_IN_ERROR = re.compile(
    r"maximum context length is\s+(\d[\d,]*)\s*tokens", re.IGNORECASE
)
#: Some servers phrase it the other way round.
_LIMIT_IN_ERROR_ALT = re.compile(
    r"(?:context|model)[^.]{0,40}?(?:limit|window)[^\d]{0,20}(\d[\d,]*)\s*tokens",
    re.IGNORECASE,
)

_CACHE_TTL_SECONDS = 3600.0


@dataclass
class ContextWindow:
    """A resolved window and where the number came from.

    The source is carried, not just the number, because "8192 because the
    server said so" and "8192 because a table guessed the model family" justify
    very different safety margins — and because an operator debugging a
    truncated answer needs to know which one they are looking at.
    """

    total_tokens: int
    source: str  # learned | probe | registry | configured | override
    model: str = ""

    def as_dict(self) -> dict:
        return {"context_tokens": self.total_tokens, "source": self.source, "model": self.model}


_lock = threading.Lock()
#: Probe results only, keyed by (endpoint, model). The PROBE is the expensive
#: step (an HTTP round-trip); the rest of the resolution is a dict lookup and a
#: few comparisons, so it is recomputed every time. Caching the finished
#: `ContextWindow` instead would key on the model alone and silently reuse one
#: settings object's answer for another's — which is exactly the class of bug
#: this module exists to prevent.
_probed: dict[tuple[str, str], tuple[float, Optional[int]]] = {}
#: Limits the provider itself reported in an error. Never expires: a server
#: stating its own limit is ground truth until the process restarts.
_learned: dict[str, int] = {}


def learn_from_error(model: str, message: str) -> Optional[int]:
    """Record a context limit the provider disclosed in an error response.

    Called from the LLM client's error path. Returns the parsed limit, or None
    if the message was not about context at all — a 400 for a malformed image
    or a bad parameter must not be mistaken for a window declaration.
    """
    if not message:
        return None
    match = _LIMIT_IN_ERROR.search(message) or _LIMIT_IN_ERROR_ALT.search(message)
    if not match:
        return None
    try:
        limit = int(match.group(1).replace(",", ""))
    except ValueError:
        return None
    if limit < 256 or limit > 10_000_000:
        # Implausible: almost certainly a number matched out of context.
        return None
    key = (model or "").strip().lower()
    with _lock:
        previous = _learned.get(key)
        _learned[key] = limit
    if previous != limit:
        logger.warning(
            "Learned context limit for %r from the provider: %d tokens%s.",
            model or "<default>", limit,
            f" (was {previous})" if previous else "",
        )
    return limit


def registry_lookup(model: str) -> Optional[int]:
    """Published window for a model id, matched on the longest key first so a
    specific variant is never swallowed by its family prefix."""
    name = (model or "").strip().lower()
    if not name:
        return None
    for key in sorted(MODEL_CONTEXT_WINDOWS, key=len, reverse=True):
        if key in name:
            return MODEL_CONTEXT_WINDOWS[key]
    return None


def probe_provider(base_url: str, api_key: str, model: str, verify_ssl: bool = True) -> Optional[int]:
    """Ask an OpenAI-compatible endpoint what its window is.

    vLLM reports `max_model_len` on `/v1/models`; some gateways report
    `context_length` or `max_context_length`. Endpoints that expose no model
    listing (including the one this platform ships pointed at) simply 404, which
    is a normal outcome here and not worth more than a debug line.
    """
    if not base_url:
        return None
    root = base_url.rstrip("/")
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    for path in ("/v1/models", "/models"):
        try:
            from app.core.llm_providers import ssl_context_for

            with httpx.Client(timeout=10, verify=ssl_context_for(verify_ssl)) as client:
                response = client.get(root + path, headers=headers)
            if response.status_code >= 400:
                continue
            payload = response.json()
        except Exception as exc:  # noqa: BLE001 — a probe must never break a request
            logger.debug("Context-window probe of %s failed: %s", root + path, exc)
            continue
        limit = _extract_limit(payload, model)
        if limit:
            logger.info("Probed context window for %r: %d tokens.", model, limit)
            return limit
    return None


def _extract_limit(payload, model: str) -> Optional[int]:
    entries = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return None
    name = (model or "").strip().lower()
    fields = ("max_model_len", "context_length", "max_context_length", "context_window")
    fallback = None
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        value = next(
            (entry[f] for f in fields if isinstance(entry.get(f), int) and entry[f] > 0), None
        )
        if value is None:
            continue
        if name and str(entry.get("id", "")).strip().lower() == name:
            return value
        fallback = fallback or value
    # A single-model server does not need its one model to match by name.
    return fallback if len(entries) == 1 else None


def _cached_probe(settings, model: str) -> Optional[int]:
    """Probe the provider at most once per (endpoint, model) per TTL."""
    base_url = getattr(settings, "llm_url", "") or ""
    if not base_url:
        return None
    key = (base_url, model.strip().lower())
    now = time.monotonic()
    with _lock:
        cached = _probed.get(key)
        if cached and cached[0] > now:
            return cached[1]
    # Outside the lock: this is an HTTP call, and holding a process-wide lock
    # across it would serialise every first request after a restart.
    result = probe_provider(
        base_url,
        getattr(settings, "llm_api_key", ""),
        model,
        getattr(settings, "llm_tls_verify", getattr(settings, "llm_verify_ssl", True)),
    )
    with _lock:
        _probed[key] = (now + _CACHE_TTL_SECONDS, result)
    return result


def resolve_context_window(settings, model: Optional[str] = None) -> ContextWindow:
    """The window to budget against for one model."""
    model = model or getattr(settings, "llm_model", "") or ""
    configured = int(getattr(settings, "llm_context_tokens", 8192) or 8192)
    key = model.strip().lower()

    if not getattr(settings, "llm_context_auto_detect", True):
        return ContextWindow(configured, "override", model)

    with _lock:
        learned = _learned.get(key)
    if learned:
        return ContextWindow(learned, "learned", model)

    provider = getattr(settings, "llm_provider", "openai_compatible")
    if provider != "anthropic":
        probed = _cached_probe(settings, model)
        if probed:
            return ContextWindow(probed, "probe", model)

    published = registry_lookup(model)
    if published:
        # The SMALLER of the two wins. Over-declaring a window is the failure
        # that produces 400s and truncated answers; under-declaring only costs
        # some context. When the registry and the operator disagree, take the
        # safe side rather than the optimistic one.
        if published < configured:
            logger.info(
                "Model %r publishes a %d-token window, below the configured %d; using %d.",
                model, published, configured, published,
            )
            return ContextWindow(published, "registry", model)
        return ContextWindow(configured, "configured", model)

    return ContextWindow(configured, "configured", model)


def peek_context_window(settings, model: Optional[str] = None) -> ContextWindow:
    """Like `resolve_context_window`, but NEVER starts a network probe.

    The pre-inference check runs on every LLM call, including the very first one
    after a restart; it must not be the thing that triggers a `/v1/models`
    round-trip. It uses whatever is already known (a limit the server stated, a
    probe result a normal resolve already cached, the registry, the configured
    number) and nothing else."""
    model = model or getattr(settings, "llm_model", "") or ""
    configured = int(getattr(settings, "llm_context_tokens", 8192) or 8192)
    key = model.strip().lower()

    if not getattr(settings, "llm_context_auto_detect", True):
        return ContextWindow(configured, "override", model)
    with _lock:
        learned = _learned.get(key)
        probed = _probed.get((getattr(settings, "llm_url", "") or "", key))
    if learned:
        return ContextWindow(learned, "learned", model)
    if probed and probed[1]:
        return ContextWindow(probed[1], "probe", model)
    published = registry_lookup(model)
    if published and published < configured:
        return ContextWindow(published, "registry", model)
    return ContextWindow(configured, "configured", model)


def reset_cache() -> None:
    """Drop probed and learned windows. Test-only, and used by the reindex path
    so a model swap is not answered from the old model's cache."""
    with _lock:
        _probed.clear()
        _learned.clear()
