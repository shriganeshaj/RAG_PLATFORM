"""Tests for the LLM/embedding provider abstraction (app.core.llm_providers)
and the dispatcher in app.core.llm_client that selects between them.

The default path (llm_provider="openai_compatible", embedding_provider=
"bge_custom" — the platform's original hardcoded vLLM + BGE-M3 deployment)
is already exercised end-to-end by test_production.py/test_streaming.py/
test_bulk_upload.py, which all still pass unchanged after this refactor —
proof the default behavior didn't move. This file covers what's new: the
dispatcher actually picking the configured provider, and the two providers
those existing tests never touched (Anthropic; OpenAI-compatible
embeddings).
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from app.core import llm_client
from app.core.llm_providers import (
    AnthropicChatProvider,
    BgeEmbeddingProvider,
    OpenAICompatibleChatProvider,
    OpenAICompatibleEmbeddingProvider,
)


# ─── Dispatcher selection ─────────────────────────────────────────────────────

def _settings(**overrides):
    base = dict(
        llm_api_key="key", llm_url="https://x/gemma/", llm_model="m",
        embedding_url="https://x/bge", embedding_model="e",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_get_chat_provider_defaults_to_openai_compatible():
    provider = llm_client._get_chat_provider(_settings())
    assert isinstance(provider, OpenAICompatibleChatProvider)
    assert provider.endpoint == "https://x/gemma/"


def test_get_chat_provider_selects_anthropic_explicitly():
    provider = llm_client._get_chat_provider(
        _settings(llm_provider="anthropic", anthropic_api_key="ak", anthropic_model="claude-x")
    )
    assert isinstance(provider, AnthropicChatProvider)
    assert provider.model == "claude-x"


def test_get_chat_provider_missing_field_falls_back_to_default():
    """A bare/partial settings object (many existing tests build one) must
    not crash just because it predates this field — absence means the
    pre-existing default provider, not an error."""
    bare = SimpleNamespace(llm_api_key="key", llm_url="https://x/", llm_model="m")
    provider = llm_client._get_chat_provider(bare)
    assert isinstance(provider, OpenAICompatibleChatProvider)


def test_get_embedding_provider_defaults_to_bge_custom():
    provider = llm_client._get_embedding_provider(_settings())
    assert isinstance(provider, BgeEmbeddingProvider)


def test_get_embedding_provider_selects_openai_compatible_explicitly():
    provider = llm_client._get_embedding_provider(
        _settings(embedding_provider="openai_compatible", embedding_api_key="ek")
    )
    assert isinstance(provider, OpenAICompatibleEmbeddingProvider)
    assert provider.api_key == "ek"


# ─── AnthropicChatProvider ─────────────────────────────────────────────────────

def test_anthropic_requires_api_key():
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        AnthropicChatProvider(base_url="https://api.anthropic.com", api_key="", model="claude-x")


def test_anthropic_splits_system_message_into_top_level_field():
    provider = AnthropicChatProvider(base_url="https://api.anthropic.com", api_key="k", model="claude-x")
    messages = [
        {"role": "system", "content": "Be concise."},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]
    payload = provider._payload(messages, temperature=0.2, max_tokens=100, model=None)
    assert payload["system"] == "Be concise."
    assert payload["messages"] == [
        {"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"},
    ]
    assert "system" not in [m.get("role") for m in payload["messages"]]


def test_anthropic_payload_omits_system_field_when_no_system_message():
    provider = AnthropicChatProvider(base_url="https://api.anthropic.com", api_key="k", model="claude-x")
    payload = provider._payload([{"role": "user", "content": "hi"}], 0.2, 100, None)
    assert "system" not in payload


class _FakeAnthropicResponse:
    def __init__(self, status_code, json_body):
        self.status_code = status_code
        self._json_body = json_body
        self.text = json.dumps(json_body)

    def json(self):
        return self._json_body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("error", request=None, response=self)


class _FakeAnthropicClient:
    def __init__(self, response):
        self._response = response

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, headers=None, json=None):
        return self._response


def test_anthropic_chat_parses_text_blocks_and_ignores_other_block_types(monkeypatch):
    body = {
        "content": [
            {"type": "text", "text": "Hello, "},
            {"type": "tool_use", "id": "x", "name": "y", "input": {}},
            {"type": "text", "text": "world."},
        ]
    }
    monkeypatch.setattr(
        "app.core.llm_providers.httpx.Client",
        lambda *a, **kw: _FakeAnthropicClient(_FakeAnthropicResponse(200, body)),
    )
    provider = AnthropicChatProvider(base_url="https://api.anthropic.com", api_key="k", model="claude-x")
    result = provider.chat([{"role": "user", "content": "hi"}], 0.2, 100, None)
    assert result == "Hello, world."


def test_anthropic_uses_x_api_key_header_not_bearer():
    provider = AnthropicChatProvider(base_url="https://api.anthropic.com", api_key="secret-key", model="claude-x")
    headers = provider._headers()
    assert headers["x-api-key"] == "secret-key"
    assert "Authorization" not in headers


class _FakeAnthropicStreamCM:
    def __init__(self, lines, status_code=200):
        self._lines = lines
        self.status_code = status_code

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_lines(self):
        return iter(self._lines)

    def read(self):
        return b""

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("error", request=None, response=self)


class _FakeAnthropicStreamingClient:
    def __init__(self, lines):
        self._lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def stream(self, method, url, headers=None, json=None):
        return _FakeAnthropicStreamCM(self._lines)


def test_anthropic_stream_chat_yields_only_text_delta_content(monkeypatch):
    lines = [
        'data: {"type": "message_start"}',
        'data: {"type": "content_block_start"}',
        'data: {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hel"}}',
        'data: {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "lo"}}',
        'data: {"type": "content_block_stop"}',
        'data: {"type": "message_stop"}',
    ]
    monkeypatch.setattr(
        "app.core.llm_providers.httpx.Client",
        lambda *a, **kw: _FakeAnthropicStreamingClient(lines),
    )
    provider = AnthropicChatProvider(base_url="https://api.anthropic.com", api_key="k", model="claude-x")
    deltas = list(provider.stream_chat([{"role": "user", "content": "hi"}], 0.2, 100, None))
    assert deltas == ["Hel", "lo"]


# ─── OpenAICompatibleEmbeddingProvider ────────────────────────────────────────

def test_openai_compatible_embedding_sorts_by_index_not_response_order():
    """The API is allowed to return items out of input order, each tagged
    with its own index — trusting response order instead of the index
    field would silently scramble which vector belongs to which input text."""
    calls = []

    def fake_with_retry(do_request, what="request"):
        calls.append(what)
        return do_request()

    provider = OpenAICompatibleEmbeddingProvider(
        base_url="https://api.openai.com/v1", api_key="k", model="text-embedding-3-small",
        with_retry=fake_with_retry,
    )

    class _Resp:
        def json(self):
            # Deliberately out of order: index 1 first, then index 0.
            return {"data": [
                {"index": 1, "embedding": [2.0, 2.0]},
                {"index": 0, "embedding": [1.0, 1.0]},
            ]}

        def raise_for_status(self):
            pass

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, headers=None, json=None):
            return _Resp()

    import app.core.llm_providers as providers_mod
    orig_client = providers_mod.httpx.Client
    providers_mod.httpx.Client = lambda *a, **kw: _Client()
    try:
        result = provider.embed(["first", "second"])
    finally:
        providers_mod.httpx.Client = orig_client

    assert result == [[1.0, 1.0], [2.0, 2.0]]
    assert calls == ["embed_texts"]


def test_openai_compatible_embedding_empty_list_short_circuits():
    provider = OpenAICompatibleEmbeddingProvider(
        base_url="https://api.openai.com/v1", api_key="k", model="text-embedding-3-small",
        with_retry=lambda fn, what="request": fn(),
    )
    assert provider.embed([]) == []
