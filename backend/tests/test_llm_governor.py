"""Admission control (app/core/llm_governor.py) and the cancellation it makes real.

The cancellation tests use a REAL local HTTP server that holds every request open and records whether
the client hung up: the property that matters (an abandoned call ends, and is not re-sent) is a socket
property, not something a mocked `chat_completion` can show.
"""
from __future__ import annotations

import http.server
import select
import threading
import time

import pytest

from app.core import llm_client
from app.core.config import get_settings
from app.core.llm_governor import (
    BACKGROUND,
    Breaker,
    CancelToken,
    LLMDeadlineExceeded,
    LLMGovernor,
    LLMOverloaded,
    LLMUnavailable,
    class_of,
    deadline_scope,
    remaining_seconds,
    request_timeout,
)
from app.core.llm_ledger import get_ledger
from app.models.schemas import NodeType, RetrievedChunk
from app.services.reranking.reranker_service import LLMReranker


def _gov(**settings) -> LLMGovernor:
    from types import SimpleNamespace

    base = dict(
        llm_governor_enabled=True, llm_provider_max_concurrency=4, llm_interactive_reserve=2,
        llm_purpose_limits={}, llm_purpose_queue_max=2, llm_breaker_threshold=3, llm_breaker_cooldown_s=0.3,
    )
    base.update(settings)
    return LLMGovernor(SimpleNamespace(**base))


# ── slots, queues, isolation ───────────────────────────────────────────────────────────────────

def test_purpose_classes():
    assert class_of("generation") == "critical"
    assert class_of("rerank") == "interactive"
    assert class_of("judge") == BACKGROUND and class_of("followups") == BACKGROUND
    assert class_of("something-new") == "interactive"          # unknown work is never silently background


def test_per_purpose_limit_and_release():
    g = _gov(llm_purpose_limits={"rerank": 1})
    a = g.acquire("rerank")
    with deadline_scope(0.15):
        with pytest.raises(LLMDeadlineExceeded):               # second caller waits, then gives up
            g.acquire("rerank")
    a.finish()
    g.acquire("rerank").finish()                                 # the slot came back


def test_queue_is_bounded_and_rejects_instead_of_waiting():
    g = _gov(llm_purpose_limits={"judge": 1}, llm_purpose_queue_max=1)
    held = g.acquire("judge")
    waiter_started = threading.Event()
    results = []

    def waiter():
        waiter_started.set()
        try:
            with deadline_scope(1.0):
                g.acquire("judge").finish()
            results.append("ran")
        except Exception as exc:  # noqa: BLE001
            results.append(type(exc).__name__)

    t = threading.Thread(target=waiter)
    t.start()
    waiter_started.wait()
    time.sleep(0.1)                                              # the first waiter now occupies the queue
    with pytest.raises(LLMOverloaded):
        g.acquire("judge")                                       # a second one is refused at once
    held.finish()
    t.join(2)
    assert results == ["ran"]
    assert g.snapshot()["purposes"]["judge"]["rejected_queue_full"] == 1


def test_background_work_cannot_take_the_interactive_reserve():
    # 4 provider slots, 2 reserved: background may hold at most 2, whatever its own limits say.
    g = _gov(llm_purpose_limits={"judge": 4, "followups": 4})
    b = [g.acquire("judge"), g.acquire("followups")]
    with deadline_scope(0.15):
        with pytest.raises(LLMDeadlineExceeded):
            g.acquire("judge")
    # ...while the answer itself still gets a slot immediately.
    t0 = time.monotonic()
    g.acquire("generation").finish()
    assert time.monotonic() - t0 < 0.1
    for s in b:
        s.finish()


def test_provider_total_is_a_hard_ceiling():
    g = _gov(llm_provider_max_concurrency=2, llm_interactive_reserve=0)
    s = [g.acquire("generation"), g.acquire("rerank")]
    with deadline_scope(0.15):
        with pytest.raises(LLMDeadlineExceeded):
            g.acquire("claim_verify")
    for x in s:
        x.finish()


# ── circuit breaker ────────────────────────────────────────────────────────────────────────────────

def test_breaker_opens_on_infrastructure_failures_then_probes_and_closes():
    import httpx

    g = _gov()
    for _ in range(3):
        with pytest.raises(httpx.ConnectError):
            with g.admit("generation", "p"):
                raise httpx.ConnectError("down")
    with pytest.raises(LLMUnavailable):                          # fails at once, no timeout burned
        g.acquire("generation", "p")
    time.sleep(0.35)                                             # cooldown over: ONE probe allowed
    probe = g.acquire("generation", "p")
    with pytest.raises(LLMUnavailable):
        g.acquire("generation", "p")                             # a second concurrent caller is not
    probe.finish()                                               # probe succeeded
    g.acquire("generation", "p").finish()                        # closed again
    assert g.snapshot()["breakers"]["p"] == "closed"


def test_a_callers_own_deadline_does_not_trip_the_breaker():
    import httpx

    g = _gov(llm_breaker_threshold=2)
    for _ in range(5):
        with pytest.raises(httpx.ReadTimeout):
            with deadline_scope(0.01):
                with g.admit("rerank", "p"):
                    time.sleep(0.05)                             # deadline passes inside the call
                    raise httpx.ReadTimeout("clipped to the deadline")
    g.acquire("rerank", "p").finish()                            # still closed
    assert g.snapshot()["purposes"]["rerank"]["deadline_timeouts"] == 5


def test_client_errors_do_not_trip_the_breaker():
    import httpx

    g = _gov(llm_breaker_threshold=2)
    req = httpx.Request("POST", "http://x")
    for _ in range(4):
        with pytest.raises(httpx.HTTPStatusError):
            with g.admit("generation", "p"):
                raise httpx.HTTPStatusError("bad", request=req, response=httpx.Response(400, request=req))
    g.acquire("generation", "p").finish()


def test_breaker_unit():
    b = Breaker(2, 0.1)
    assert b.allow()
    b.failure(); b.failure()
    assert b.state() == "open" and not b.allow()
    time.sleep(0.12)
    assert b.allow() and not b.allow()
    b.failure()                                                  # failed probe re-opens
    assert b.state() == "open"


# ── deadline plumbing ─────────────────────────────────────────────────────────────────────────────

def test_deadline_scope_nests_to_the_tighter_bound_and_request_timeout_is_clipped():
    assert remaining_seconds() is None and request_timeout(120) == 120
    with deadline_scope(10):
        with deadline_scope(0.5):
            assert request_timeout(120) <= 0.5
        assert request_timeout(120) > 5
        with deadline_scope(60):                                 # a looser inner scope cannot extend it
            assert remaining_seconds() <= 10


# ── cancellation, against a real socket ──────────────────────────────────────────────────────────────

class _HangingServer:
    """Accepts a chat request, then holds it. Records arrivals and whether the client disconnected."""

    def __init__(self, hold_seconds: float = 9.0):
        outer = self
        self.arrivals = 0
        self.disconnects = 0
        self.lock = threading.Lock()

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):  # silence
                pass

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("content-length", 0))
                self.rfile.read(length)
                with outer.lock:
                    outer.arrivals += 1
                end = time.monotonic() + hold_seconds
                while time.monotonic() < end:
                    readable, _, _ = select.select([self.connection], [], [], 0.05)
                    if readable:
                        try:
                            if self.connection.recv(1, 0x2) == b"":      # MSG_PEEK: EOF == hung up
                                with outer.lock:
                                    outer.disconnects += 1
                                return
                        except OSError:
                            with outer.lock:
                                outer.disconnects += 1
                            return
                body = b'{"choices":[{"message":{"content":"{\\"scores\\": [0.5]}"},"finish_reason":"stop"}]}'
                self.send_response(200)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _chunks(n: int):
    return [
        RetrievedChunk(
            chunk_id=f"c{i}", document_id="d", collection_id="col", text=f"passage {i} " * 20,
            score=1.0 - i / 10, node_type=NodeType.TEXT, retrieved_via="hybrid", page_number=1,
        )
        for i in range(n)
    ]


@pytest.fixture()
def hanging(monkeypatch):
    server = _HangingServer()
    settings = get_settings().model_copy(update={
        "llm_url": server.url, "llm_api_key": "test", "llm_provider": "openai_compatible",
        "llm_max_retries": 3, "llm_retry_backoff": 0.01, "rate_limit_enabled": False,
    })
    monkeypatch.setattr(llm_client, "get_settings", lambda: settings)
    # Warm every first-use cost (tokenizer, HTTP client, batch planner) against a server that answers at
    # once, so the timed assertions below measure the deadline and not process start-up.
    quick = _HangingServer(hold_seconds=0)
    warm = settings.model_copy(update={"llm_url": quick.url})
    monkeypatch.setattr(llm_client, "get_settings", lambda: warm)
    try:
        llm_client.chat_completion([{"role": "user", "content": "warm up"}], purpose="rerank")
        LLMReranker(settings=warm.model_copy(update={"cache_enabled": False, "rerank_input_k": 4})).rerank(
            "warm up", _chunks(4), top_k=3,
        )
    finally:
        quick.close()
    monkeypatch.setattr(llm_client, "get_settings", lambda: settings)
    llm_client.get_governor().reset()
    get_ledger().reset()
    yield server, settings
    server.close()


def test_deadline_ends_a_blocked_call_and_closes_the_connection(hanging):
    server, _ = hanging
    t0 = time.monotonic()
    with pytest.raises(Exception) as caught:
        with deadline_scope(0.6):
            llm_client.chat_completion([{"role": "user", "content": "x"}], purpose="rerank")
    assert "Timeout" in type(caught.value).__name__, repr(caught.value)
    elapsed = time.monotonic() - t0
    assert elapsed < 1.5, f"the call outlived its 0.6 s deadline ({elapsed:.1f}s)"
    time.sleep(0.3)
    assert server.arrivals == 1, "a rerank call must not be re-sent after it timed out"
    assert server.disconnects == 1, "the connection must be closed so the server can abort the request"


def test_reranker_timeout_leaves_nothing_running_and_reports_degraded(hanging):
    server, settings = hanging
    s = settings.model_copy(update={
        "rerank_timeout_ms": 3000, "rerank_backend": "llm", "cache_enabled": False, "rerank_input_k": 4,
        "rerank_min_score": 0.0,
    })
    chunks = _chunks(4)
    order = [c.chunk_id for c in chunks]
    reranker = LLMReranker(settings=s)
    t0 = time.monotonic()
    out = reranker.rerank("what is x?", chunks, top_k=3)
    elapsed = time.monotonic() - t0
    stats = reranker.last_stats
    assert elapsed < 4.5
    assert stats.status == "degraded" and not stats.reranked
    assert "rerank_timeout" in stats.fallbacks
    assert [c.chunk_id for c in out] == order[:3], "retrieval order must be preserved"
    time.sleep(0.4)
    assert server.arrivals == stats.batches == 1, "no retry may multiply the inference load"
    assert server.disconnects == server.arrivals, "every abandoned request must have been hung up"


def test_cancel_token_stops_queued_calls():
    g = _gov(llm_purpose_limits={"rerank": 1})
    held = g.acquire("rerank")
    token = CancelToken()
    errors = []

    def waiter():
        try:
            with deadline_scope(5.0, token):
                g.acquire("rerank")
        except Exception as exc:  # noqa: BLE001
            errors.append(type(exc).__name__)

    t = threading.Thread(target=waiter)
    t.start()
    time.sleep(0.1)
    token.cancel()
    t.join(2)
    assert errors == ["LLMCancelled"]
    held.finish()
