"""Tests for production-hardening: retry, query-embedding cache, rate limiter."""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app.core import llm_client
from app.core.rate_limit import RateLimiter


# -- Retry -----------------------------------------------------------------

def _patch_retry_settings(monkeypatch, retries=2, backoff=0.0):
    monkeypatch.setattr(
        llm_client, "get_settings",
        lambda: SimpleNamespace(llm_max_retries=retries, llm_retry_backoff=backoff),
    )


def test_with_retry_succeeds_after_transient_failures(monkeypatch):
    _patch_retry_settings(monkeypatch, retries=3)
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise httpx.ConnectError("boom")
        return "ok"

    assert llm_client._with_retry(flaky) == "ok"
    assert calls["n"] == 3


def test_with_retry_gives_up_after_max(monkeypatch):
    _patch_retry_settings(monkeypatch, retries=2)

    def always_fail():
        raise httpx.ConnectError("down")

    with pytest.raises(httpx.ConnectError):
        llm_client._with_retry(always_fail)


def test_with_retry_does_not_retry_non_retryable(monkeypatch):
    _patch_retry_settings(monkeypatch, retries=5)
    calls = {"n": 0}

    def bad_request():
        calls["n"] += 1
        raise ValueError("client bug")  # not a transient network error

    with pytest.raises(ValueError):
        llm_client._with_retry(bad_request)
    assert calls["n"] == 1  # no retries


def test_is_retryable_classification():
    assert llm_client._is_retryable(httpx.TimeoutException("t"))
    assert llm_client._is_retryable(httpx.ConnectError("c"))
    resp500 = httpx.Response(503, request=httpx.Request("GET", "http://x"))
    assert llm_client._is_retryable(httpx.HTTPStatusError("e", request=resp500.request, response=resp500))
    resp400 = httpx.Response(400, request=httpx.Request("GET", "http://x"))
    assert not llm_client._is_retryable(httpx.HTTPStatusError("e", request=resp400.request, response=resp400))
    assert not llm_client._is_retryable(ValueError("x"))


# -- Query embedding cache -------------------------------------------------

def test_query_embedding_cache_avoids_recompute(monkeypatch):
    llm_client._embed_query_cached.cache_clear()
    calls = {"n": 0}

    def fake_embed_texts(texts):
        calls["n"] += 1
        return [[0.1, 0.2, 0.3]]

    monkeypatch.setattr(llm_client, "embed_texts", fake_embed_texts)

    v1 = llm_client.embed_text("same query")
    v2 = llm_client.embed_text("same query")
    v3 = llm_client.embed_text("different query")

    assert v1 == [0.1, 0.2, 0.3]
    assert v1 == v2
    assert calls["n"] == 2  # cached hit for the repeat; new call for the different text
    llm_client._embed_query_cached.cache_clear()


# -- Rate limiter ----------------------------------------------------------

def test_rate_limiter_allows_up_to_max_then_blocks():
    rl = RateLimiter(max_requests=3, window_seconds=60)
    assert rl.allow("ip1", now=1000.0)
    assert rl.allow("ip1", now=1000.1)
    assert rl.allow("ip1", now=1000.2)
    assert not rl.allow("ip1", now=1000.3)  # 4th within window blocked


def test_rate_limiter_window_slides():
    rl = RateLimiter(max_requests=1, window_seconds=60)
    assert rl.allow("ip1", now=1000.0)
    assert not rl.allow("ip1", now=1030.0)   # still inside window
    assert rl.allow("ip1", now=1061.0)       # window passed -> allowed again


def test_rate_limiter_is_per_key():
    rl = RateLimiter(max_requests=1, window_seconds=60)
    assert rl.allow("ip1", now=1000.0)
    assert rl.allow("ip2", now=1000.0)       # different key, own budget
    assert not rl.allow("ip1", now=1000.0)
