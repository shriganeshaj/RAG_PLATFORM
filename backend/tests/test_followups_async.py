"""Follow-up suggestions are produced AFTER the answer: the stream closes at `done` and the client
fetches them separately. Offline: the model call is replaced by a function that can be held open."""
from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.api import chat as chat_module
from app.api import deps
from app.core.config import get_settings
from app.main import app
from app.services.response import followups_async as fa
from tests.test_streaming import (  # reuse the streaming test doubles
    _StreamingFakeGeneration,
    _chunk_for_stream,
    _parse_sse,
    _wire_stream,
)


@pytest.fixture
def client():
    fa.get_followup_store().clear()
    yield TestClient(app)
    app.dependency_overrides.clear()


def _use_settings(monkeypatch, **overrides):
    settings = get_settings().model_copy(update={
        "claim_verification_enabled": False, "followup_suggestions_enabled": True, **overrides,
    })
    monkeypatch.setattr(chat_module, "get_settings", lambda: settings)
    return settings


def _poll(client, trace_id, want, timeout=5.0):
    end = time.monotonic() + timeout
    body = {}
    while time.monotonic() < end:
        body = client.get(f"/api/chat/{trace_id}/followups").json()
        if body["status"] == want:
            return body
        time.sleep(0.05)
    return body


def test_async_mode_closes_the_stream_without_waiting_for_the_followup_call(client, monkeypatch):
    _use_settings(monkeypatch, followups_mode="async")
    _wire_stream([_chunk_for_stream()], generation=_StreamingFakeGeneration(deltas=["An", " answer."]))
    started, release = threading.Event(), threading.Event()

    def slow_followups(query, answer, settings):
        started.set()
        release.wait(10)                       # a model call that takes "forever"
        return ["What next?", "Why?"]

    monkeypatch.setattr(chat_module, "generate_followups", slow_followups)
    monkeypatch.setattr(chat_module, "guard_followups", lambda items, q, a, access: items)

    t0 = time.monotonic()
    resp = client.post("/api/chat/stream", json={"query": "q", "collection_id": "col_1"})
    elapsed = time.monotonic() - t0
    assert resp.status_code == 200
    assert elapsed < 3.0, "the stream must close without waiting for the follow-up call"

    events = _parse_sse(resp.text)
    assert "followups" not in [kind for kind, _ in events], "no follow-up frame is sent in async mode"
    done = next(d for kind, d in events if kind == "done")
    trace_id = done["trace_id"]
    assert done["followups_status"] == {"status": "pending", "url": f"/api/chat/{trace_id}/followups"}

    assert started.wait(3), "the background call must actually start"
    assert client.get(f"/api/chat/{trace_id}/followups").json()["status"] == "pending"
    release.set()
    ready = _poll(client, trace_id, "ready")
    assert ready["status"] == "ready" and ready["followups"] == ["What next?", "Why?"]


def test_inline_mode_keeps_the_old_contract(client, monkeypatch):
    _use_settings(monkeypatch, followups_mode="inline", followups_max_wait_ms=2000)
    _wire_stream([_chunk_for_stream()], generation=_StreamingFakeGeneration(deltas=["An", " answer."]))
    monkeypatch.setattr(chat_module, "generate_followups", lambda q, a, s: ["Inline?"])
    monkeypatch.setattr(chat_module, "guard_followups", lambda items, q, a, access: items)
    resp = client.post("/api/chat/stream", json={"query": "q", "collection_id": "col_1"})
    events = _parse_sse(resp.text)
    assert [d["followups"] for kind, d in events if kind == "followups"] == [["Inline?"]]
    assert next(d for kind, d in events if kind == "done")["followups_status"] is None


def test_a_failing_followup_call_never_affects_the_answer(client, monkeypatch):
    _use_settings(monkeypatch, followups_mode="async")
    _wire_stream([_chunk_for_stream()], generation=_StreamingFakeGeneration(deltas=["Fine."]))

    def boom(query, answer, settings):
        raise RuntimeError("model down")

    monkeypatch.setattr(chat_module, "generate_followups", boom)
    monkeypatch.setattr(chat_module, "guard_followups", lambda items, q, a, access: items)
    resp = client.post("/api/chat/stream", json={"query": "q", "collection_id": "col_1"})
    events = _parse_sse(resp.text)
    assert "".join(d["text"] for kind, d in events if kind == "delta") == "Fine."
    trace_id = next(d for kind, d in events if kind == "done")["trace_id"]
    assert _poll(client, trace_id, "failed")["status"] == "failed"


def test_unknown_trace_is_404(client):
    assert client.get("/api/chat/not-a-trace/followups").status_code == 404


def test_disabled_suggestions_start_nothing(client, monkeypatch):
    _use_settings(monkeypatch, followups_mode="async", followup_suggestions_enabled=False)
    _wire_stream([_chunk_for_stream()], generation=_StreamingFakeGeneration(deltas=["Fine."]))
    called = []
    monkeypatch.setattr(chat_module, "generate_followups", lambda *a, **k: called.append(1) or [])
    resp = client.post("/api/chat/stream", json={"query": "q", "collection_id": "col_1"})
    done = next(d for kind, d in _parse_sse(resp.text) if kind == "done")
    assert done["followups_status"] is None and not called


# ── the store / launcher on their own ────────────────────────────────────────────────────────────

def test_launch_skips_instead_of_queueing_when_the_backlog_is_full(monkeypatch):
    store = fa.get_followup_store()
    store.clear()
    gate = threading.Event()
    settings = get_settings().model_copy(update={"followups_queue_max": 1})
    fa.begin("t1", None, None)
    fa.begin("t2", None, None)
    fa.launch("t1", lambda: (gate.wait(5), ["a"])[1], settings)        # occupies the single slot
    fa.launch("t2", lambda: ["b"], settings)                           # refused at once
    assert store.get("t2").status == fa.SKIPPED and store.get("t2").reason == "busy"
    gate.set()
    end = time.monotonic() + 3
    while store.get("t1").status == fa.PENDING and time.monotonic() < end:
        time.sleep(0.02)
    assert store.get("t1").status == fa.READY and store.get("t1").followups == ["a"]


def test_store_expires_entries_and_is_bounded():
    store = fa.FollowupStore(ttl_seconds=0.05, max_entries=3)
    for i in range(5):
        store.begin(f"t{i}", None, None)
    assert store.get("t0") is None and store.get("t4") is not None     # oldest evicted past the bound
    time.sleep(0.08)
    assert store.get("t4") is None                                     # and everything expires
