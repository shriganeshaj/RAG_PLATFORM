"""
LLM/embedding provider implementations. `llm_client.py` is the stable public
API every call site in this codebase uses (chat_completion,
stream_chat_completion, embed_texts, embed_text) — it selects and dispatches
to one of these based on Settings.llm_provider / Settings.embedding_provider.
This module never imports from llm_client.py (retry logic is passed in as a
callable, not imported) so the two modules can import each other freely
without a circular-import cycle.

Chat providers:
  - OpenAICompatibleChatProvider: any endpoint speaking the OpenAI chat-
    completions JSON shape (choices[0].message.content; SSE deltas at
    `data: {...}` with `choices[0].delta.content`). Covers this platform's
    own vLLM deployment (the pre-existing hardcoded default — llm_url is
    a non-standard root path, not /v1/chat/completions, which is why this
    posts to base_url directly rather than assuming a fixed suffix) plus
    OpenAI itself, Ollama (OpenAI-compat mode), Groq, Mistral, and most
    other hosted/self-hosted LLM servers, through configuration alone.
  - AnthropicChatProvider: genuinely different wire protocol — system
    prompt is a top-level request field, not a "system"-role message;
    auth is an x-api-key header, not Authorization: Bearer; the response
    is a list of typed content blocks, not choices[0].message.content;
    streaming uses named SSE events (content_block_delta), not a bare
    delta object. Included specifically to prove the abstraction holds for
    a non-OpenAI-shaped API, not just config-swapping something already
    compatible.

Embedding providers (selected independently of the chat provider):
  - BgeEmbeddingProvider: this platform's existing remote BGE-M3 endpoint —
    custom, non-OpenAI shape (POST /embed {"text": "<str>"} ->
    {"embedding": [...]}), one text per call, fanned out concurrently for a
    batch. The pre-existing hardcoded default, unchanged.
  - OpenAICompatibleEmbeddingProvider: standard OpenAI embeddings shape
    (POST /embeddings {"input": [...], "model": ...} ->
    {"data": [{"embedding": [...]}, ...]}), genuinely batched in one call.
"""
from __future__ import annotations

import json
import threading
from contextlib import contextmanager
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Iterator, Protocol

import httpx

from app.core.logger import get_logger

logger = get_logger(__name__)

# One pooled HTTP client per TLS-verify setting, shared by every provider call.
# Opening a fresh httpx.Client per call paid DNS + TCP + TLS every time: measured
# against the deployed gateway, 511 ms p50 / 917 ms p95 per call with a new client
# versus 54 ms / 91 ms on a reused connection. httpx.Client is thread-safe; each call
# still passes its own timeout. Idle connections expire well before typical server
# keep-alive limits, and a reused connection the server already closed surfaces as a
# TransportError, which llm_client._with_retry retries. Keyed by (verify, timeout) so each
# call site keeps its own timeout, and by the httpx.Client class so a test that swaps it
# gets its fake rather than a cached real client.
_CLIENTS: dict[tuple, httpx.Client] = {}
_CLIENTS_LOCK = threading.Lock()


_SSL_CONTEXTS: dict = {}
#: Its OWN lock, never `_CLIENTS_LOCK`: `shared_client` holds that one while it builds a client, and building a
#: client asks for a TLS context. Taking the same non-reentrant lock twice froze the process (the first
#: client for a `verify` value that was not already cached deadlocked, and every later client creation
#: queued behind it).
_SSL_LOCK = threading.Lock()


def ssl_context_for(verify):
    """ONE TLS context per `verify` setting, shared by every client.

    Building a context loads the CA bundle (`load_verify_locations`), measured at ~0.7 s on this machine,
    and the client cache below is keyed by timeout, so a cold process built three of them (chat, stream,
    embeddings) = ~2 s spent before the first model call could be sent -- charged to that call's deadline.
    A context is safe to share between clients and threads."""
    if not isinstance(verify, (bool, str)):
        return verify                               # already a context
    key = verify
    ctx = _SSL_CONTEXTS.get(key)
    if ctx is None:
        with _SSL_LOCK:
            ctx = _SSL_CONTEXTS.get(key)
            if ctx is None:
                try:
                    ctx = httpx.create_ssl_context(verify=verify)
                except Exception:  # noqa: BLE001 - an httpx version without it: let httpx build its own
                    ctx = verify
                _SSL_CONTEXTS[key] = ctx
    return ctx


def shared_client(verify=True, timeout: float = 60.0) -> httpx.Client:
    key = (verify if isinstance(verify, (bool, str)) else id(verify), timeout, httpx.Client)
    client = _CLIENTS.get(key)
    if client is not None:
        return client
    context = ssl_context_for(verify)               # before taking _CLIENTS_LOCK (see _SSL_LOCK)
    with _CLIENTS_LOCK:
        client = _CLIENTS.get(key)
        if client is None:
            client = httpx.Client(
                timeout=timeout, verify=context,
                limits=httpx.Limits(max_connections=64, max_keepalive_connections=32, keepalive_expiry=30.0),
            )
            _CLIENTS[key] = client
        return client


def _deadline_kwargs(default: float) -> dict:
    """`timeout=` for one request when the caller set a deadline, else nothing (the client's own
    default applies, exactly as before). The timeout is what is LEFT of the deadline, so a call whose
    caller has moved on is closed at that moment rather than at the 120 s default; closing the
    connection is how a serving engine learns to abort the request."""
    from app.core.llm_governor import remaining_seconds, request_timeout

    if remaining_seconds() is None:
        return {}
    return {"timeout": request_timeout(default)}


def _stream_usage_enabled() -> bool:
    try:
        from app.core.config import get_settings

        return bool(getattr(get_settings(), "llm_stream_usage_enabled", True))
    except Exception:  # noqa: BLE001
        return True


def _pooling_enabled() -> bool:
    try:
        from app.core.config import get_settings

        return bool(getattr(get_settings(), "llm_http_pooling_enabled", True))
    except Exception:  # noqa: BLE001 — settings unavailable: keep the default
        return True


@contextmanager
def pooled_client(verify=True, timeout: float = 60.0) -> Iterator[httpx.Client]:
    """`with pooled_client(...) as client:` -- the shared client, never closed per call.
    LLM_HTTP_POOLING_ENABLED=false restores one client per call, closed afterwards."""
    if _pooling_enabled():
        yield shared_client(verify, timeout)
        return
    with httpx.Client(timeout=timeout, verify=ssl_context_for(verify)) as client:
        yield client


# A streamed answer that has not finished after this long is cut off (httpx's own timeout is per
# read, so a server trickling bytes would otherwise hold the connection and thread forever).
STREAM_MAX_SECONDS = 600.0


def _learn_context_limit(model: str, body: str) -> None:
    """Feed a provider error body to the context-window learner.

    A server that rejects a prompt usually states its own limit in the message
    ("This model's maximum context length is 8192 tokens"). Recording it turns
    a one-off failure into a permanently better budget for every subsequent
    request, instead of the same failure being rediscovered each time.

    Import is local and the call is wrapped: a reporting side-effect must never
    change the exception the caller sees, and this module deliberately keeps no
    import-time dependency on the rest of app.core.
    """
    try:
        from app.core.model_context import learn_from_error

        if learn_from_error(model, body or "") is not None:
            # The provider rejected a prompt as too long: one the pre-inference
            # check should have caught. Counted so monitoring can see it.
            from app.core.token_budget import GLOBAL_STATS

            GLOBAL_STATS.overflow()
    except Exception:  # noqa: BLE001 — never mask the original provider error
        logger.debug("Could not parse a context limit from the provider error.", exc_info=True)


class ChatProvider(Protocol):
    def chat(self, messages: list[dict], temperature: float, max_tokens: int, model: str | None) -> str: ...

    def stream_chat(
        self, messages: list[dict], temperature: float, max_tokens: int, model: str | None,
    ) -> Iterator[str]: ...


class EmbeddingProvider(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


# ─── Chat: OpenAI-compatible ─────────────────────────────────────────────────

class OpenAICompatibleChatProvider:
    def __init__(self, base_url: str, api_key: str, model: str, verify_ssl: bool = True):
        if not api_key:
            raise RuntimeError(
                "LLM_API_KEY is not set. Copy backend/.env.example to backend/.env "
                "and fill in the key."
            )
        self.endpoint = base_url.rstrip("/") + "/"
        self.api_key = api_key
        self.model = model
        self.verify_ssl = verify_ssl
        # Provider-reported facts about the LAST call (finish_reason, usage). llm_client reads this to
        # replace its estimates; absent when the server does not send them.
        self.last_meta: dict = {}

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    def chat(self, messages: list[dict], temperature: float, max_tokens: int, model: str | None) -> str:
        payload = {
            "model": model or self.model, "messages": messages,
            "temperature": temperature, "max_tokens": max_tokens,
        }
        with pooled_client(self.verify_ssl, timeout=120) as client:
            resp = client.post(self.endpoint, headers=self._headers(), json=payload, **_deadline_kwargs(120))
            if resp.status_code >= 400:
                # A chat endpoint always explains a 4xx in the body — context
                # overflow, a bad parameter, a rejected image. raise_for_status
                # discards that, which turns a self-describing "maximum
                # context length is 16385 tokens..." into a bare "400 Bad
                # Request" with nothing to act on.
                logger.error(
                    "chat_completion %s from %s: %s",
                    resp.status_code, self.endpoint, resp.text[:600],
                )
                _learn_context_limit(model or self.model, resp.text)
            resp.raise_for_status()
            data = resp.json()
            choice = data["choices"][0]
            self.last_meta = {"finish_reason": choice.get("finish_reason"), "usage": data.get("usage") or {}}
            return choice["message"]["content"] or ""

    def stream_chat(
        self, messages: list[dict], temperature: float, max_tokens: int, model: str | None,
    ) -> Iterator[str]:
        payload = {
            "model": model or self.model, "messages": messages,
            "temperature": temperature, "max_tokens": max_tokens, "stream": True,
        }
        if _stream_usage_enabled():
            # The final chunk then carries the server's own token counts.
            payload["stream_options"] = {"include_usage": True}
        self.last_meta = {}
        with pooled_client(self.verify_ssl, timeout=180) as client:
            with client.stream(
                "POST", self.endpoint, headers=self._headers(), json=payload, **_deadline_kwargs(180),
            ) as resp:
                if resp.status_code >= 400:
                    body = resp.read()
                    logger.error(
                        "stream_chat_completion %s from %s: %s",
                        resp.status_code, self.endpoint, body[:600],
                    )
                    _learn_context_limit(
                        model or self.model, body.decode("utf-8", errors="replace")
                    )
                    resp.raise_for_status()

                # Hand the caller a way to close this stream from another thread (client disconnect / stop):
                # a blocked read cannot be interrupted, but closing the response ends it at once.
                on_open = getattr(self, "on_open", None)
                closer = getattr(resp, "close", None)
                if on_open is not None and callable(closer):
                    on_open(closer)

                # httpx's timeout is per READ, so a server that trickles one byte every few
                # seconds would hold this thread (and the caller's connection) indefinitely.
                # An answer that has not finished by the deadline is cut off.
                deadline = time.monotonic() + STREAM_MAX_SECONDS
                for line in resp.iter_lines():
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"The model stream exceeded {STREAM_MAX_SECONDS:.0f}s.")
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[len("data:"):].strip()
                    if data == "[DONE]":
                        return
                    try:
                        obj = json.loads(data)
                    except json.JSONDecodeError:
                        # A keep-alive comment or a malformed frame — skip
                        # rather than aborting a live stream over one line.
                        continue
                    if obj.get("usage"):
                        self.last_meta["usage"] = obj["usage"]
                    choices = obj.get("choices") or [{}]
                    reason = choices[0].get("finish_reason")
                    if reason:
                        self.last_meta["finish_reason"] = reason
                    delta = (choices[0].get("delta") or {}).get("content")
                    if delta:
                        yield delta


# ─── Chat: Anthropic ──────────────────────────────────────────────────────────

class AnthropicChatProvider:
    def __init__(self, base_url: str, api_key: str, model: str, version: str = "2023-06-01"):
        if not api_key:
            raise RuntimeError(
                "ANTHROPIC_API_KEY is not set. Copy backend/.env.example to "
                "backend/.env and fill in the key."
            )
        self.endpoint = base_url.rstrip("/") + "/v1/messages"
        self.api_key = api_key
        self.model = model
        self.version = version

    def _headers(self) -> dict:
        return {
            "x-api-key": self.api_key,
            "anthropic-version": self.version,
            "Content-Type": "application/json",
        }

    @staticmethod
    def _split_system(messages: list[dict]) -> tuple[str, list[dict]]:
        """Anthropic takes the system prompt as a top-level request field,
        not a "system"-role message — pull it out, preserving the order of
        the remaining user/assistant turns."""
        system_parts = [str(m.get("content", "")) for m in messages if m.get("role") == "system"]
        rest = [m for m in messages if m.get("role") != "system"]
        return "\n\n".join(p for p in system_parts if p), rest

    def _payload(self, messages: list[dict], temperature: float, max_tokens: int, model: str | None) -> dict:
        system, rest = self._split_system(messages)
        payload: dict = {
            "model": model or self.model, "messages": rest,
            "temperature": temperature, "max_tokens": max_tokens,
        }
        if system:
            payload["system"] = system
        return payload

    def chat(self, messages: list[dict], temperature: float, max_tokens: int, model: str | None) -> str:
        payload = self._payload(messages, temperature, max_tokens, model)
        with pooled_client(timeout=120) as client:
            resp = client.post(self.endpoint, headers=self._headers(), json=payload)
            if resp.status_code >= 400:
                logger.error(
                    "chat_completion (anthropic) %s from %s: %s",
                    resp.status_code, self.endpoint, resp.text[:600],
                )
            resp.raise_for_status()
            data = resp.json()
            blocks = data.get("content") or []
            return "".join(b.get("text", "") for b in blocks if b.get("type") == "text")

    def stream_chat(
        self, messages: list[dict], temperature: float, max_tokens: int, model: str | None,
    ) -> Iterator[str]:
        payload = {**self._payload(messages, temperature, max_tokens, model), "stream": True}
        with pooled_client(timeout=180) as client:
            with client.stream("POST", self.endpoint, headers=self._headers(), json=payload) as resp:
                if resp.status_code >= 400:
                    body = resp.read()
                    logger.error(
                        "stream_chat_completion (anthropic) %s from %s: %s",
                        resp.status_code, self.endpoint, body[:600],
                    )
                    resp.raise_for_status()

                for line in resp.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[len("data:"):].strip()
                    if not data:
                        continue
                    try:
                        obj = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if obj.get("type") != "content_block_delta":
                        continue
                    delta = obj.get("delta") or {}
                    if delta.get("type") == "text_delta":
                        text = delta.get("text")
                        if text:
                            yield text


# ─── Embeddings: this platform's existing BGE-M3 endpoint ───────────────────

class BgeEmbeddingProvider:
    """Preserves the pre-existing behavior exactly: the endpoint accepts one
    text per call, so a batch is fanned out concurrently (order preserved —
    ThreadPoolExecutor.map returns results in input order)."""

    def __init__(self, base_url: str, with_retry: Callable, concurrency: int = 8, verify=True):
        self.endpoint = base_url.rstrip("/") + "/embed"
        self._with_retry = with_retry
        # bool, or a CA-bundle path. Was hardcoded False with no way to turn it on.
        self.verify = verify
        self.concurrency = max(1, concurrency)

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        concurrency = max(1, min(self.concurrency, len(texts)))
        if concurrency == 1 or len(texts) == 1:
            return [self._embed_one(t) for t in texts]
        with ThreadPoolExecutor(max_workers=concurrency) as ex:
            return list(ex.map(self._embed_one, texts))

    def _embed_one(self, text: str) -> list[float]:
        """Thread-safe: the pooled client serves parallel calls over reused connections."""
        def _do() -> httpx.Response:
            with pooled_client(self.verify, timeout=60) as client:
                resp = client.post(self.endpoint, json={"text": text}, **_deadline_kwargs(60))
                resp.raise_for_status()
                return resp

        return self._with_retry(_do, what="embed_texts").json()["embedding"]


# ─── Embeddings: OpenAI-compatible ───────────────────────────────────────────

class OpenAICompatibleEmbeddingProvider:
    """Standard shape, genuinely batched in one call (unlike BgeEmbeddingProvider,
    which fans out one call per text because that endpoint is one-at-a-time)."""

    def __init__(self, base_url: str, api_key: str, model: str, with_retry: Callable, verify=True):
        self.endpoint = base_url.rstrip("/") + "/embeddings"
        self.api_key = api_key
        self.model = model
        self._with_retry = with_retry
        self.verify = verify

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []

        def _do() -> httpx.Response:
            with pooled_client(self.verify, timeout=60) as client:
                resp = client.post(
                    self.endpoint,
                    headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                    json={"input": texts, "model": self.model},
                )
                resp.raise_for_status()
                return resp

        data = self._with_retry(_do, what="embed_texts").json()
        # The API returns items possibly out of input order but each tagged
        # with its own "index" — sort by it rather than trusting list order.
        items = sorted(data["data"], key=lambda item: item.get("index", 0))
        return [item["embedding"] for item in items]
