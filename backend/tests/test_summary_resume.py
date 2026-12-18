"""
Resumable, idempotent summarization and rate-limit-aware retries.

These pin the properties that matter operationally: a rerun makes no model
calls for finished work, the cache survives a restart, a prompt or model change
can never serve a stale summary, and a 429 is retried rather than failing.
"""
import json
from types import SimpleNamespace

import httpx
import pytest

from app.core import llm_client
from app.services.summarization import summarization_service as ss
from app.services.summarization.summary_cache import (
    SummaryCache, cache_key, record_failure,
)
from app.services.summarization.summarization_service import SummarizationService


def test_cache_key_changes_when_any_input_changes():
    base = cache_key("model-a", "system", "user text", 512)
    assert cache_key("model-a", "system", "user text", 512) == base
    assert cache_key("model-b", "system", "user text", 512) != base
    assert cache_key("model-a", "system v2", "user text", 512) != base
    assert cache_key("model-a", "system", "user text!", 512) != base
    assert cache_key("model-a", "system", "user text", 1024) != base


def test_cache_key_separates_fields_that_would_otherwise_collide():
    # "ab" + "c" and "a" + "bc" must not produce the same key.
    assert cache_key("m", "ab", "c", 1) != cache_key("m", "a", "bc", 1)


def test_cache_survives_a_restart(tmp_path):
    path = tmp_path / "cache.db"
    first = SummaryCache(path)
    first.put("k1", "model", "a finished summary")
    first.close()

    reopened = SummaryCache(path)
    assert reopened.get("k1") == "a finished summary"
    assert reopened.get("missing") is None


def _service(tmp_path, complete_calls):
    settings = SimpleNamespace(
        llm_model="model-a",
        summary_cache_path=str(tmp_path / "cache.db"),
        summary_failures_path=str(tmp_path / "failures.jsonl"),
        summarize_max_concurrency=1,
    )
    service = SummarizationService(settings=settings, complete_fn=lambda *a: "unused")
    return service


def test_a_rerun_makes_no_model_calls_for_finished_work(tmp_path, monkeypatch):
    calls = []

    def fake_chat(messages, temperature, max_tokens):
        calls.append(messages[-1]["content"])
        return f"summary of {len(calls)}"

    monkeypatch.setattr(ss, "chat_completion", fake_chat)
    service = _service(tmp_path, calls)

    first = service._llm_complete("sys", "section one", 300)
    second = service._llm_complete("sys", "section one", 300)
    assert first == second == "summary of 1"
    assert len(calls) == 1, "the second, identical call must be a cache hit"

    # A changed section is the only thing recomputed.
    service._llm_complete("sys", "section two", 300)
    assert len(calls) == 2


def test_empty_model_output_is_not_cached(tmp_path, monkeypatch):
    replies = iter(["", "a real summary"])
    monkeypatch.setattr(ss, "chat_completion", lambda **_: next(replies))
    service = _service(tmp_path, None)

    assert service._llm_complete("sys", "text", 300) == ""
    assert service._llm_complete("sys", "text", 300) == "a real summary"


def test_failed_section_is_dead_lettered(tmp_path):
    path = tmp_path / "failures.jsonl"
    record_failure(path, error="ReadTimeout: slow", section_sha="abc123", chars=4000)
    record_failure(path, error="HTTP 500", section_sha="def456", chars=900)

    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [entry["section_sha"] for entry in lines] == ["abc123", "def456"]
    assert lines[0]["error"].startswith("ReadTimeout")


def _status_error(code, headers=None):
    request = httpx.Request("POST", "http://llm.test/v1/chat")
    response = httpx.Response(code, headers=headers or {}, request=request)
    return httpx.HTTPStatusError(f"HTTP {code}", request=request, response=response)


def test_rate_limit_is_retryable_and_server_retry_after_is_obeyed():
    assert llm_client._is_retryable(_status_error(429)) is True
    assert llm_client._is_retryable(_status_error(503)) is True
    assert llm_client._is_retryable(_status_error(400)) is False

    advised = _status_error(429, {"retry-after": "7"})
    assert llm_client._retry_delay(advised, attempt=0, base=0.5) == 7.0


def test_backoff_is_jittered_and_grows():
    err = _status_error(503)
    delays = [llm_client._retry_delay(err, attempt=2, base=1.0) for _ in range(50)]
    assert all(2.0 <= d <= 6.0 for d in delays)  # 4s base, +/-50% jitter
    assert len(set(round(d, 6) for d in delays)) > 1  # not a fixed value


def test_a_429_is_retried_until_it_succeeds(monkeypatch):
    monkeypatch.setattr(llm_client.time, "sleep", lambda _s: None)
    attempts = {"n": 0}

    def flaky():
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise _status_error(429)
        return "ok"

    assert llm_client._with_retry(flaky, "test call") == "ok"
    assert attempts["n"] == 3


def _chunk(page, idx, path):
    return SimpleNamespace(page_number=page, node_index=idx, section_path=path, text="x", display_text="x")


def test_chunks_group_into_parts_in_reading_order():
    chunks = [
        _chunk(2, 0, "Book I > Chapter 1"),
        _chunk(1, 0, "Book I > Chapter 1"),
        _chunk(3, 0, "Book II > Chapter 1"),
        _chunk(4, 0, "Book II > Chapter 2"),
        _chunk(5, 0, ""),
    ]
    parts = SummarizationService._group_by_part(chunks)
    assert [name for name, _ in parts] == ["Book I", "Book II", "Front matter"]
    assert [len(members) for _, members in parts] == [2, 2, 1]


def test_a_document_without_headings_is_one_part(tmp_path, monkeypatch):
    service = _service(tmp_path, None)
    monkeypatch.setattr(service, "summarize", lambda chunks, job_id=None: "flat summary")
    chunks = [_chunk(1, 0, ""), _chunk(2, 0, "")]
    assert service.summarize_hierarchical(chunks) == "flat summary"
