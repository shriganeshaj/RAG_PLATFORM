"""
LLM client. Centralizing this means generation, evaluation (LLM-judged),
and ingestion all share one client — and swapping providers only touches
this file and app.core.llm_providers.

Every function below (chat_completion, stream_chat_completion, embed_texts,
embed_text) keeps its exact original signature and behavior for the default
configuration — this module is now a thin dispatcher: it reads
Settings.llm_provider / Settings.embedding_provider, builds the matching
provider from app.core.llm_providers, and calls it. Retry logic
(_with_retry/_is_retryable below) stays HERE rather than moving into the
providers, for two reasons: it's provider-agnostic (every provider's
transient-failure shape — timeouts, connection drops, 5xx — is the same),
and it's directly unit-tested against this module (tests/test_production.py).

Provider selection:
  llm_provider: "openai_compatible" (default — this is what the platform's
    original hardcoded vLLM deployment at https://chatops.mkcl.org/gemma/
    is, unchanged) or "anthropic".
  embedding_provider: "bge_custom" (default — the platform's original
    hardcoded remote BGE-M3 endpoint, unchanged) or "openai_compatible".
See app.core.llm_providers for what each provider's actual wire protocol is.
"""
from __future__ import annotations

import random
import sys
import threading
import time
from functools import lru_cache
from typing import Callable, Iterator, TypeVar

import httpx
import numpy as np

from app.core.config import get_settings
from app.core.llm_providers import (
    AnthropicChatProvider,
    BgeEmbeddingProvider,
    ChatProvider,
    EmbeddingProvider,
    OpenAICompatibleChatProvider,
    OpenAICompatibleEmbeddingProvider,
)
from app.core.llm_governor import (
    NO_RETRY_PURPOSES,
    LLMAdmissionError,
    deadline_expired,
    get_governor,
    is_cancelled,
    remaining_seconds,
)
from app.core.logger import get_logger

logger = get_logger(__name__)

T = TypeVar("T")


def _get_chat_provider(settings) -> ChatProvider:
    # getattr with a default throughout: many existing tests build a
    # partial SimpleNamespace settings object without these new fields —
    # absence must mean "use the pre-existing default provider", not a
    # crash (same convention as every other settings.<new_flag> read added
    # to this codebase, e.g. rerank_min_score).
    provider = getattr(settings, "llm_provider", "openai_compatible")
    if provider == "anthropic":
        return AnthropicChatProvider(
            base_url=getattr(settings, "anthropic_url", "https://api.anthropic.com"),
            api_key=getattr(settings, "anthropic_api_key", ""),
            model=getattr(settings, "anthropic_model", ""),
            version=getattr(settings, "anthropic_version", "2023-06-01"),
        )
    return OpenAICompatibleChatProvider(
        base_url=settings.llm_url,
        api_key=settings.llm_api_key,
        model=settings.llm_model,
        verify_ssl=getattr(settings, "llm_tls_verify", getattr(settings, "llm_verify_ssl", True)),
    )


def current_chat_model(settings) -> str:
    """The configured chat model name, for attribution (usage tracking,
    logging) rather than dispatch — mirrors `_get_chat_provider`'s provider
    selection without constructing a provider. getattr-with-default
    throughout, same convention as `_get_chat_provider`: this is called from
    the chat pipeline's usage-tracking path, which also has to tolerate a
    test's partial settings object that never touches the real provider."""
    provider = getattr(settings, "llm_provider", "openai_compatible")
    if provider == "anthropic":
        return getattr(settings, "anthropic_model", "") or "anthropic"
    return getattr(settings, "llm_model", "") or "unknown"


def _get_embedding_provider(settings) -> EmbeddingProvider:
    provider = getattr(settings, "embedding_provider", "bge_custom")
    if provider == "openai_compatible":
        return OpenAICompatibleEmbeddingProvider(
            base_url=settings.embedding_url,
            api_key=getattr(settings, "embedding_api_key", ""),
            model=settings.embedding_model,
            with_retry=_with_retry,
            # Verified unless EMBEDDING_VERIFY_SSL=false is set explicitly: unlike the
            # legacy BGE endpoint this provider always verified, and following
            # LLM_VERIFY_SSL here would have quietly weakened it.
            verify=(
                getattr(settings, "llm_ca_bundle", "")
                or getattr(settings, "embedding_verify_ssl", None) is not False
            ),
        )
    return BgeEmbeddingProvider(
        base_url=settings.embedding_url,
        with_retry=_with_retry,
        concurrency=getattr(settings, "ingest_embed_concurrency", 8),
        verify=getattr(settings, "embedding_tls_verify", getattr(settings, "llm_verify_ssl", True)),
    )


def _is_retryable(exc: Exception) -> bool:
    """Transient failures worth retrying: timeouts, connection drops, 429, 5xx."""
    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return code == 429 or code >= 500
    return False


def _retry_delay(exc: Exception, attempt: int, base: float) -> float:
    """Seconds to wait before retry `attempt`.

    A 429 that names its wait via Retry-After is obeyed (capped at a minute).
    Otherwise exponential backoff with jitter, so parallel workers throttled
    together do not all retry in the same instant and throttle again.
    """
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
        advised = exc.response.headers.get("retry-after", "").strip()
        if advised.isdigit():
            return min(float(advised), 60.0)
    return base * (2 ** attempt) * random.uniform(0.5, 1.5)


def _with_retry(
    do_request: Callable[[], T], what: str = "request", stats: dict | None = None,
    max_retries: int | None = None,
) -> T:
    """Run `do_request`, retrying transient errors with exponential backoff.

    `stats`, when given, receives `attempts` and `slept_s` (back-off time, which is
    queueing from the caller's point of view, not provider time).

    `max_retries` caps the retries for THIS call below the configured `llm_max_retries` (0 = send
    once). A retry is never started once the caller's deadline has passed or it has been cancelled,
    and a back-off sleep is clipped to the time left: a call whose caller already gave up must not
    go on to send the same request again."""
    settings = get_settings()
    limit = settings.llm_max_retries if max_retries is None else min(settings.llm_max_retries, max(0, max_retries))
    last_exc: Exception | None = None
    for attempt in range(limit + 1):
        if stats is not None:
            stats["attempts"] = attempt + 1
        try:
            return do_request()
        except Exception as exc:  # noqa: BLE001 — re-raised below if not retryable
            if not _is_retryable(exc) or attempt >= limit:
                raise
            if deadline_expired() or is_cancelled():
                raise
            last_exc = exc
            backoff = _retry_delay(exc, attempt, settings.llm_retry_backoff)
            left = remaining_seconds()
            if left is not None and backoff >= left:
                raise                       # the back-off alone would outlive the deadline
            logger.warning(
                "%s failed (attempt %d/%d): %s; retrying in %.2fs",
                what, attempt + 1, limit + 1, exc, backoff,
            )
            if stats is not None:
                stats["slept_s"] = stats.get("slept_s", 0.0) + backoff
            time.sleep(backoff)
    raise last_exc  # pragma: no cover - loop always returns or raises


def _throttle(settings, messages: list[dict], max_tokens: int, model: str | None = None) -> None:
    """Wait for a rate-limit slot (requests/min + tokens/min) before a call.
    A no-op unless LLM_RATE_LIMIT_RPM / _TPM are set. Shared across workers when
    Redis is configured."""
    from app.core.token_budget import preflight
    from app.services.ratelimit.token_bucket import get_rate_limiter

    # Validate the full serialized prompt BEFORE spending a rate-limit slot or a
    # network round-trip on a request that cannot fit.
    preflight(settings, messages, max_tokens, model, label="chat")
    limiter = get_rate_limiter(settings)
    if limiter is None:
        return
    from app.core.tokens import count_message_tokens

    limiter.acquire(
        count_message_tokens(messages) + int(max_tokens),
        max_wait=float(getattr(settings, "llm_rate_limit_max_wait_seconds", 120.0)),
    )


# ─── Chat client (dispatches to the configured provider) ────────────────────

def chat_completion(
    messages: list[dict],
    temperature: float = 0.2,
    max_tokens: int = 800,
    model: str | None = None,
    purpose: str | None = None,
) -> str:
    """
    A message's `content` may be either a plain string or a list of OpenAI-style
    content parts (`{"type": "text", ...}` / `{"type": "image_url", ...}`) — the
    payload is passed through untouched, so multimodal requests need no special
    handling here (Anthropic's provider does its own translation of this shape
    into content blocks). `model` overrides the configured default for one
    call, which is how the vision stage targets a separate vision deployment
    when one is configured.

    `purpose` labels the call in the model-call ledger (app.core.llm_ledger); when
    omitted the enclosing `llm_scope(purpose=...)` is used. Every call is recorded,
    successful or not.
    """
    settings = get_settings()
    provider = _get_chat_provider(settings)
    rec = _begin_record(settings, messages, model, purpose, stream=False)
    rec.max_tokens = int(max_tokens)
    stats: dict = {}
    t_start = time.perf_counter()
    t_send = None
    try:
        # Admission: a slot for this purpose (bounded queue, deadline, circuit breaker). A refusal
        # raises before anything is sent, so a rejected call costs the endpoint nothing.
        with get_governor().admit(rec.purpose, _provider_key(settings)):
            _throttle(settings, messages, max_tokens, model)
            t_send = time.perf_counter()
            output = _with_retry(
                lambda: provider.chat(messages, temperature, max_tokens, model),
                what="chat_completion", stats=stats,
                max_retries=0 if rec.purpose in NO_RETRY_PURPOSES else None,
            )
    except Exception as exc:
        _finish_record(rec, t_start, t_send, stats, "", error=exc, provider=provider)
        raise
    _finish_record(rec, t_start, t_send, stats, output or "", provider=provider)
    return output


def _provider_key(settings) -> str:
    """Identity of the endpoint calls go to: breaker state and the provider budget are per endpoint."""
    if getattr(settings, "llm_provider", "openai_compatible") == "anthropic":
        return "anthropic:" + str(getattr(settings, "anthropic_url", ""))
    return "chat:" + str(getattr(settings, "llm_url", "default"))


# ─── Model-call ledger plumbing ──────────────────────────────────────────────

#: calling module -> purpose. Inferred from the stack so call sites (and the many test
#: doubles that replace `chat_completion`) keep their exact signatures. A function name in
#: the key narrows it: the same module can make different kinds of call.
_PURPOSE_BY_CALLER = {
    "generation_service.generate_fallback": "generation_fallback",
    "generation_service": "generation",
    "reranker_service": "rerank", "evaluation_service": "judge", "ragas_eval": "ragas",
    "claim_extractor": "claim_extract", "claim_verifier": "claim_verify",
    "answer_repairer": "answer_repair", "answer_planner": "answer_plan",
    "retrieval_planner": "retrieval_plan", "rewriter_service": "query_rewrite",
    "spellcheck_service": "spellcheck", "enrichment": "followups",
    "summarization_service": "summarization", "vision_service": "vision",
    "table_service": "table_summary", "entity_service": "entity_extraction",
    "service": "guardrail",
}


def _infer_purpose() -> str:
    try:
        frame = sys._getframe(2)
        for _ in range(8):
            if frame is None:
                break
            module = frame.f_globals.get("__name__", "")
            if module and not module.endswith("llm_client"):
                short = module.rsplit(".", 1)[-1]
                return (
                    _PURPOSE_BY_CALLER.get(f"{short}.{frame.f_code.co_name}")
                    or _PURPOSE_BY_CALLER.get(short) or "unlabelled"
                )
            frame = frame.f_back
    except Exception:  # noqa: BLE001
        pass
    return "unlabelled"


def _begin_record(settings, messages, model, purpose, stream: bool):
    from app.core.llm_ledger import CallRecord, current_purpose, current_trace_id
    from app.core.tokens import count_message_tokens

    try:
        images = sum(
            1 for m in messages if isinstance(m.get("content"), list)
            for part in m["content"] if isinstance(part, dict) and part.get("type") == "image_url"
        )
        prompt_tokens = count_message_tokens(messages, image_count=images)
    except Exception:  # noqa: BLE001 — accounting must never fail a call
        prompt_tokens = 0
    from app.core.llm_governor import class_of, remaining_seconds
    from app.core.llm_ledger import current_request_id

    resolved = purpose or current_purpose() or _infer_purpose()
    left = remaining_seconds()
    return CallRecord(
        purpose=resolved,
        model=model or current_chat_model(settings),
        stream=stream, trace_id=current_trace_id(), started_at=time.time(),
        prompt_tokens=prompt_tokens,
        request_id=current_request_id() or "",
        workload=class_of(resolved),
        deadline_ms=None if left is None else max(0.0, left * 1000.0),
    )


def _classify_outcome(rec, error: BaseException) -> None:
    """How the call ended, in the vocabulary the rest of the system reports (see CallRecord.outcome)."""
    from app.core.llm_governor import (
        LLMCancelled, LLMDeadlineExceeded, LLMOverloaded, LLMUnavailable, deadline_expired, is_cancelled,
    )

    if isinstance(error, LLMOverloaded):
        rec.outcome = "skipped_overloaded"
    elif isinstance(error, LLMUnavailable):
        rec.outcome = "breaker_open"
    elif isinstance(error, LLMCancelled):
        rec.outcome = "cancelled"
    elif isinstance(error, LLMDeadlineExceeded):
        rec.outcome = "timed_out"
    elif isinstance(error, (httpx.TimeoutException, TimeoutError)) and rec.deadline_ms is not None and (
        deadline_expired() or rec.total_ms >= rec.deadline_ms - 50
    ):
        rec.outcome = "timed_out"
        # The read timeout was clipped to the deadline, so this exception IS the client closing the socket.
        rec.connection_closed_on_deadline = True
    elif is_cancelled():
        rec.outcome = "cancelled"
        rec.connection_closed_on_deadline = isinstance(error, (httpx.TransportError, httpx.TimeoutException))
    else:
        rec.outcome = "provider_error"


def _finish_record(rec, t_start, t_send, stats, text, error=None, t_first=None, provider=None) -> None:
    """Close a CallRecord. `t_send` is when the request left (None if it never did)."""
    from app.core.llm_ledger import get_ledger
    from app.core.tokens import count_tokens

    try:
        now = time.perf_counter()
        rec.total_ms = (now - t_start) * 1000.0
        slept = float(stats.get("slept_s", 0.0)) * 1000.0
        rec.attempts = int(stats.get("attempts", 1))
        pre = ((t_send if t_send is not None else now) - t_start) * 1000.0
        rec.queue_ms = pre + slept
        rec.retry_ms = slept
        rec.provider_ms = max(0.0, rec.total_ms - rec.queue_ms)
        rec.completion_tokens = count_tokens(text) if text else 0
        # No provider surfaces finish_reason, so hitting the cap is inferred (within the
        # tokenizer's drift): the only way a caller can tell an answer was cut off.
        rec.hit_cap = bool(rec.max_tokens and rec.completion_tokens >= 0.97 * rec.max_tokens)
        # What the server itself reported beats the estimates above: its own token counts, and the
        # real stop reason ("length" = the output was cut at max_tokens).
        meta = getattr(provider, "last_meta", None) if provider is not None else None
        if isinstance(meta, dict) and meta:
            usage = meta.get("usage") or {}
            if usage.get("prompt_tokens"):
                rec.prompt_tokens = int(usage["prompt_tokens"])
            if usage.get("completion_tokens"):
                rec.completion_tokens = int(usage["completion_tokens"])
            if usage:
                rec.usage_source = "server"
            reason = meta.get("finish_reason")
            if reason:
                rec.finish_reason = str(reason)
                rec.hit_cap = reason == "length"
        if t_first is not None and t_send is not None:
            rec.ttft_ms = (t_first - t_send) * 1000.0
            gen_s = max(1e-6, now - t_first)
            if rec.completion_tokens > 1:
                rec.tokens_per_second = (rec.completion_tokens - 1) / gen_s
        elif rec.provider_ms > 0 and rec.completion_tokens:
            rec.tokens_per_second = rec.completion_tokens / (rec.provider_ms / 1000.0)
        if error is not None:
            rec.status = "error"
            rec.error = type(error).__name__
            _classify_outcome(rec, error)
        if rec.deadline_ms is not None:
            rec.overrun_ms = max(0.0, rec.total_ms - rec.deadline_ms)
        get_ledger().record(rec)
    except Exception:  # noqa: BLE001
        logger.debug("model-call ledger write failed", exc_info=True)


# ─── Streaming chat completions (TTFT) ───────────────────────────────────────
# Measured against the deployed endpoint: a ~200-word answer took 10.1s to
# return in full versus 2.6s to first token when streamed (74% faster to first
# visible output).

def stream_chat_completion(
    messages: list[dict],
    temperature: float = 0.2,
    max_tokens: int = 800,
    model: str | None = None,
    purpose: str | None = None,
    trace_id: str | None = None,
) -> Iterator[str]:
    """Yield text deltas as the model produces them.

    This is a plain function that returns the generator, on purpose: the model-call
    ledger must attribute the call (purpose from the calling module, trace from the
    request's `llm_scope`) at CALL time. A generator body only starts on the first
    `next()`, which can run in a different worker thread with a different context.
    """
    settings = get_settings()
    rec = _begin_record(settings, messages, model, purpose, stream=True)
    if trace_id:
        rec.trace_id = trace_id
    return _stream_chat_completion(messages, temperature, max_tokens, model, rec)


def _stream_chat_completion(messages, temperature, max_tokens, model, rec) -> Iterator[str]:
    """Generator half of `stream_chat_completion`.

    Retry only covers the CONNECTION — once a delta has been yielded to the
    caller, a mid-stream failure is NOT retried (the caller may already have
    forwarded earlier deltas to a client; silently restarting would duplicate
    or corrupt what was already sent). It propagates instead, so the caller
    can end its own stream cleanly (e.g. an SSE `error` event). This retry
    loop is provider-agnostic — it just re-drives provider.stream_chat()
    from the top, which is why it stays here rather than inside each provider.
    """
    settings = get_settings()
    provider = _get_chat_provider(settings)
    rec.max_tokens = int(max_tokens)
    stats: dict = {}
    t_start = time.perf_counter()
    t_send = t_first = None
    parts: list[str] = []
    failure: Exception | None = None
    # So a client disconnect can CLOSE this stream while a read is blocked (llm_governor.abort_inflight).
    from app.core.llm_governor import register_inflight, unregister_inflight, was_aborted

    opened: list = []

    def _on_open(closer) -> None:
        opened.append(closer)
        register_inflight(rec.trace_id, closer)

    provider.on_open = _on_open
    slot = None
    try:
        # Admission happens when the stream starts being consumed; the slot is held until the
        # stream ends, is closed by the consumer, or fails -- the call occupies the endpoint that long.
        slot = get_governor().acquire(rec.purpose, _provider_key(settings)) if get_governor().enabled() else None
        _throttle(settings, messages, max_tokens, model)
        last_exc: Exception | None = None
        # Streaming retries cover the CONNECTION only (see the docstring), and not at all for purposes
        # that have their own fallback.
        attempts_allowed = 0 if rec.purpose in NO_RETRY_PURPOSES else settings.llm_max_retries
        for attempt in range(attempts_allowed + 1):
            started = False
            stats["attempts"] = attempt + 1
            t_send = time.perf_counter()
            try:
                for delta in provider.stream_chat(messages, temperature, max_tokens, model):
                    if t_first is None:
                        t_first = time.perf_counter()
                    started = True
                    parts.append(delta)
                    yield delta
                return
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if (started or attempt >= attempts_allowed or deadline_expired() or is_cancelled()
                        or was_aborted(rec.trace_id)):
                    raise                       # an aborted stream is not retried: the caller left
                last_exc = exc
                backoff = _retry_delay(exc, attempt, settings.llm_retry_backoff)
                left = remaining_seconds()
                if left is not None and backoff >= left:
                    raise
                logger.warning(
                    "stream_chat_completion connection failed (attempt %d/%d): %s; retrying in %.2fs",
                    attempt + 1, attempts_allowed + 1, exc, backoff,
                )
                # t_send is re-stamped on the next attempt, so the failed attempt and
                # this back-off are already inside queue time (t_send - t_start).
                time.sleep(backoff)
        if last_exc:  # pragma: no cover - loop always returns or raises
            raise last_exc
    except GeneratorExit:
        raise  # consumer cancelled; the finally block still records what was produced
    except Exception as exc:
        failure = exc
        raise
    finally:
        for closer in opened:
            unregister_inflight(rec.trace_id, closer)
        if slot is not None:
            slot.finish(failure, deadline_induced=failure is not None and (
                isinstance(failure, LLMAdmissionError) or deadline_expired() or is_cancelled()
                or was_aborted(rec.trace_id)
            ))
        _finish_record(
            rec, t_start, t_send, stats, "".join(parts), error=failure, t_first=t_first,
            provider=provider,
        )


# ─── Embeddings (dispatches to the configured provider) ─────────────────────


def _normalize(vectors: list[list[float]]) -> list[list[float]]:
    """L2-normalise a batch of vectors (matches normalize=True on the server)."""
    arr = np.array(vectors, dtype="float32")
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms[norms == 0] = 1e-12
    return (arr / norms).tolist()


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed a batch of texts via the configured embedding provider (see
    Settings.embedding_provider / app.core.llm_providers). Each provider's
    own embed() decides how it wants to batch — bge_custom's endpoint takes
    one text per call so it fans out concurrently internally;
    openai_compatible's endpoint takes a real batch in one call."""
    if not texts:
        return []
    settings = get_settings()
    provider = _get_embedding_provider(settings)
    return _normalize(provider.embed(texts))


# Query embeddings are cached in two tiers: the same query text under the same embedding model re-embeds to the same
# vector, so repeated queries skip the network call. Document embeddings (embed_texts) are NOT cached here -- they are
# unique and one-shot (ingestion has its own durable cache).
#
#   L1  this process's LRU, keyed (text, embedding config version) -- the version is part of the key so a model change
#       cannot serve a vector from the old model even without a restart.
#   L2  Redis (app/core/cache_service.py), shared by every worker. Concurrent identical misses -- in this process and,
#       through a short lease, across workers -- collapse onto ONE call to the embedding endpoint.
#
# Only a complete vector is ever stored (right dimension, finite, not all zero); a failed or short embedding is not.
def embedding_config_version(settings) -> str:
    """Everything that makes two vectors for the same text different: provider, model, dimension, endpoint, and the
    L2 normalisation applied by `embed_texts`. Digest only -- the endpoint URL never reaches a key in the clear."""
    from app.core.cache_service import stable_hash

    return stable_hash(
        "embedding-config-v1", getattr(settings, "embedding_provider", ""), getattr(settings, "embedding_model", ""),
        getattr(settings, "embedding_dim", ""), getattr(settings, "embedding_url", ""), "l2", length=16,
    )


_EMBED_SOURCE = threading.local()


def _embed_query_l2(text: str) -> tuple[tuple[float, ...], str]:
    from app.core import cache_service as cs

    settings = get_settings()
    dim = int(getattr(settings, "embedding_dim", 0) or 0)
    cache = cs.get_cache()
    key = cache.make_key(
        cs.EMBEDDING, embedding_config_version(settings), getattr(settings, "embedding_version", ""), dim,
        cs.query_fingerprint(text),
    )

    def decode(data, _meta):
        vector = cs.decode_vector(data, dim)
        return tuple(vector) if vector is not None else None

    return cache.get_or_compute(
        cs.EMBEDDING, key, lambda: tuple(embed_texts([text])[0]),
        encode=lambda v: (cs.encode_vector(v), {}), decode=decode,
        cacheable=lambda v: cs.valid_vector(v, dim), calls=lambda _v: 1, ledger_purpose="embedding",
    )


@lru_cache(maxsize=512)
def _embed_query_cached(text: str, version: str = "") -> tuple[float, ...]:
    value, source = _embed_query_l2(text)
    _EMBED_SOURCE.value = source              # only runs on an L1 miss, so the caller can tell L1 from the rest
    return value


def embed_text_with_source(text: str) -> tuple[list[float], str]:
    """The query embedding and where it came from: l1 | hit (Redis) | peer | collapsed | miss | bypass."""
    _EMBED_SOURCE.value = "l1"
    vector = _embed_query_cached(text, embedding_config_version(get_settings()))
    return list(vector), getattr(_EMBED_SOURCE, "value", "l1")


def embed_text(text: str) -> list[float]:
    return embed_text_with_source(text)[0]
