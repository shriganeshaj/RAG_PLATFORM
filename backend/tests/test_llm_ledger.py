"""The model-call ledger: every call is recorded with purpose, queue vs provider time, tokens,
TTFT and cap-hit, whether it came through chat_completion or the stream, and whether it ran
on the request thread or in a pool."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.core import llm_client
from app.core.llm_ledger import get_ledger, llm_scope, submit_in_context


class _Provider:
    def __init__(self, delay=0.02, text="hello world " * 20, fail_first=0):
        self.delay, self.text, self.fail = delay, text, fail_first

    def chat(self, messages, temperature, max_tokens, model):
        time.sleep(self.delay)
        if self.fail:
            self.fail -= 1
            import httpx
            raise httpx.ConnectError("boom")
        return self.text

    def stream_chat(self, messages, temperature, max_tokens, model):
        time.sleep(self.delay)
        for word in self.text.split(" "):
            yield word + " "


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    get_ledger().reset()
    monkeypatch.setattr(llm_client, "_throttle", lambda *a, **k: time.sleep(0.01))
    yield
    get_ledger().reset()


def _use(monkeypatch, provider):
    monkeypatch.setattr(llm_client, "_get_chat_provider", lambda s: provider)


def test_blocking_call_is_recorded_with_split_timings(monkeypatch):
    _use(monkeypatch, _Provider())
    with llm_scope(trace_id="t1", purpose="judge"):
        out = llm_client.chat_completion([{"role": "user", "content": "q"}], max_tokens=50)
    assert out
    rec = get_ledger().for_trace("t1")[0]
    assert rec["purpose"] == "judge" and rec["status"] == "ok"
    assert rec["queue_ms"] >= 9 and rec["provider_ms"] >= 18          # throttle 10ms, provider 20ms
    assert rec["prompt_tokens"] > 0 and rec["completion_tokens"] > 0
    assert rec["tokens_per_second"] > 0


def test_stream_records_ttft_and_tokens_per_second(monkeypatch):
    _use(monkeypatch, _Provider(delay=0.05))
    with llm_scope(trace_id="t2"):
        deltas = llm_client.stream_chat_completion([{"role": "user", "content": "q"}], max_tokens=500)
    # context captured at CALL time: leaving the scope before iterating must not lose the trace
    text = "".join(deltas)
    assert text
    rec = get_ledger().for_trace("t2")[0]
    assert rec["stream"] is True and rec["ttft_ms"] >= 45 and rec["completion_tokens"] > 5


def test_error_is_recorded_and_still_raised(monkeypatch):
    class Boom(_Provider):
        def chat(self, *a, **k):
            raise ValueError("bad")
    _use(monkeypatch, Boom())
    with llm_scope(trace_id="t3"), pytest.raises(ValueError):
        llm_client.chat_completion([{"role": "user", "content": "q"}])
    rec = get_ledger().for_trace("t3")[0]
    assert rec["status"] == "error" and rec["error"] == "ValueError"


def test_retry_backoff_counts_as_queue_not_provider(monkeypatch):
    _use(monkeypatch, _Provider(delay=0.0, fail_first=1))
    monkeypatch.setattr(llm_client, "_retry_delay", lambda *a, **k: 0.2)
    with llm_scope(trace_id="t4"):
        llm_client.chat_completion([{"role": "user", "content": "q"}])
    rec = get_ledger().for_trace("t4")[0]
    assert rec["attempts"] == 2 and rec["queue_ms"] >= 190 and rec["provider_ms"] < 100


def test_output_at_the_cap_is_flagged_as_probably_truncated(monkeypatch):
    _use(monkeypatch, _Provider(text="word " * 400))
    with llm_scope(trace_id="t5"):
        llm_client.chat_completion([{"role": "user", "content": "q"}], max_tokens=64)
    assert get_ledger().for_trace("t5")[0]["hit_cap"] is True
    assert get_ledger().trace_summary("t5")["purposes"]["unlabelled"]["hit_token_cap"] == 1


def test_pool_threads_keep_the_trace_only_through_submit_in_context(monkeypatch):
    _use(monkeypatch, _Provider(delay=0.0))
    call = lambda: llm_client.chat_completion([{"role": "user", "content": "q"}])   # noqa: E731
    with ThreadPoolExecutor(2) as pool, llm_scope(trace_id="t6"):
        pool.submit(call).result()                       # plain submit: context is lost
        submit_in_context(pool, call).result()           # propagated
    assert len(get_ledger().for_trace("t6")) == 1


def test_purpose_is_inferred_from_the_calling_module(monkeypatch):
    _use(monkeypatch, _Provider(delay=0.0))
    from app.services.response import enrichment
    monkeypatch.setattr(enrichment, "chat_completion", llm_client.chat_completion)
    enrichment.generate_followups("q", "an answer", type("S", (), {"followup_suggestions_enabled": True})())
    assert "followups" in get_ledger().snapshot()["purposes"]


def test_cache_hits_are_counted_separately_from_calls():
    ledger = get_ledger()
    ledger.cache_hit("summarization")
    ledger.cache_hit("summarization")
    snap = ledger.snapshot()
    assert snap["calls"] == 0 and snap["cache_hits"] == {"summarization": 2}
