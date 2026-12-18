"""A client that goes away must stop the model call made on its behalf.

Real sockets: a local server holds a streamed reply open and records whether the caller hung up. The
property is a socket property -- a mocked `stream_chat_completion` could not show it.
"""
from __future__ import annotations

import http.server
import select
import threading
import time

import pytest

from app.core import llm_client
from app.core.config import get_settings
from app.core.llm_governor import abort_inflight, register_inflight, unregister_inflight, was_aborted


class _SlowStreamServer:
    """Accepts a streaming chat request, sends the headers, then holds it before the first token."""

    def __init__(self, hold_seconds: float = 8.0):
        outer = self
        self.arrivals = 0
        self.hangups = 0
        self.finished = 0
        self.lock = threading.Lock()

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):  # noqa: N802
                self.rfile.read(int(self.headers.get("content-length", 0)))
                with outer.lock:
                    outer.arrivals += 1
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                self.wfile.flush()
                end = time.monotonic() + hold_seconds
                while time.monotonic() < end:
                    r, _, _ = select.select([self.connection], [], [], 0.05)
                    if r:
                        try:
                            if self.connection.recv(1, 0x2) == b"":
                                with outer.lock:
                                    outer.hangups += 1
                                return
                        except OSError:
                            with outer.lock:
                                outer.hangups += 1
                            return
                try:
                    self.wfile.write(b'data: {"choices":[{"delta":{"content":"late"}}]}\n\ndata: [DONE]\n\n')
                    with outer.lock:
                        outer.finished += 1
                except OSError:
                    with outer.lock:
                        outer.hangups += 1

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def slow(monkeypatch):
    server = _SlowStreamServer()
    s = get_settings().model_copy(update={
        "llm_url": server.url, "llm_api_key": "t", "llm_provider": "openai_compatible", "llm_max_retries": 3,
        "llm_retry_backoff": 0.01, "rate_limit_enabled": False,
    })
    monkeypatch.setattr(llm_client, "get_settings", lambda: s)
    # Pay the cold-process costs (tokenizer, TLS context, window probe: several seconds on first use) before
    # the timed part, exactly as the governor tests do -- this test measures the abort, not start-up.
    from app.core.inference_warmup import warm_inference_path

    warm_inference_path(s)
    quick = _SlowStreamServer(hold_seconds=0)
    try:
        warm = s.model_copy(update={"llm_url": quick.url})
        monkeypatch.setattr(llm_client, "get_settings", lambda: warm)
        "".join(llm_client.stream_chat_completion([{"role": "user", "content": "warm"}], purpose="generation"))
    finally:
        quick.close()
    monkeypatch.setattr(llm_client, "get_settings", lambda: s)
    server.arrivals = server.hangups = server.finished = 0
    yield server
    server.close()


def test_aborting_a_trace_closes_the_blocked_stream_and_the_provider_sees_the_hangup(slow):
    trace = "trace_disconnect_1"
    errors, started = [], threading.Event()

    def consume():
        try:
            started.set()
            for _ in llm_client.stream_chat_completion([{"role": "user", "content": "hi"}], purpose="generation", trace_id=trace):
                pass
        except Exception as exc:  # noqa: BLE001
            errors.append(type(exc).__name__)

    t = threading.Thread(target=consume, daemon=True)
    t.start()
    started.wait(2)
    deadline = time.monotonic() + 15
    while slow.arrivals == 0 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert slow.arrivals == 1, "the request never reached the provider"
    t0 = time.monotonic()
    assert abort_inflight(trace) == 1, "the open stream must be registered and closed"
    t.join(3)
    assert not t.is_alive(), "a blocked read must end when its stream is closed (it would otherwise wait 8 s)"
    assert time.monotonic() - t0 < 2.0
    time.sleep(0.3)
    assert slow.hangups == 1 and slow.finished == 0, "the provider must see the caller hang up, not complete the reply"
    assert slow.arrivals == 1, "an aborted stream must not be retried"
    assert errors, "the consumer is told the stream was cut"


def test_a_stream_that_opens_after_the_abort_is_closed_on_arrival():
    trace = "trace_disconnect_2"
    abort_inflight(trace)                                   # the client was already gone
    assert was_aborted(trace)
    closed = []
    register_inflight(trace, lambda: closed.append(1))
    assert closed == [1]


def test_unregistering_removes_the_closer():
    closer = lambda: None   # noqa: E731
    register_inflight("trace_x", closer)
    unregister_inflight("trace_x", closer)
    assert abort_inflight("trace_unrelated") == 0


def test_a_stream_that_finishes_normally_is_not_touched(monkeypatch):
    server = _SlowStreamServer(hold_seconds=0.1)
    s = get_settings().model_copy(update={"llm_url": server.url, "llm_api_key": "t", "llm_provider": "openai_compatible",
                                          "rate_limit_enabled": False})
    monkeypatch.setattr(llm_client, "get_settings", lambda: s)
    try:
        out = "".join(llm_client.stream_chat_completion([{"role": "user", "content": "hi"}], purpose="generation", trace_id="trace_ok"))
    finally:
        server.close()
    assert out == "late" and server.hangups == 0 and server.finished == 1
    assert abort_inflight("trace_ok") == 0, "a finished stream leaves nothing registered"
