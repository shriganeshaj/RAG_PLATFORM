"""The producer side: how finished and failed requests reach the diagnostics store, and the small
instrumentation additions (ledger retry time, Redis access stats, Langfuse level/status)."""
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.models.schemas import ExecutionMode
from app.services.observability import observability_service as obs_module
from app.services.observability.observability_service import ObservabilityService, _langfuse_status


class MemStore:
    """Just the metadata-store surface ObservabilityService touches."""

    def __init__(self):
        self.traces = {}

    def upsert_trace(self, trace):
        self.traces[trace.trace_id] = trace

    def get_trace(self, trace_id):
        return self.traces.get(trace_id)

    def get_collection(self, collection_id):
        return SimpleNamespace(tenant_id="tenant_x") if collection_id else None


class FakeTracker:
    def __init__(self):
        self.payloads = []
        self._lock = threading.Lock()

    def track_diagnostic(self, payload):
        with self._lock:
            self.payloads.append(payload)


@pytest.fixture
def tracker(monkeypatch):
    t = FakeTracker()
    import app.telemetry.tracker as tracker_module

    monkeypatch.setattr(tracker_module, "get_tracker", lambda: t)
    from app.diagnostics import recorder

    recorder.reset_tenant_cache()
    return t


@pytest.fixture
def service(tmp_path):
    return ObservabilityService(str(tmp_path / "traces.jsonl"), MemStore(), settings=SimpleNamespace(
        trace_redact=False, langfuse_capture_content=True, embedding_version="e1", retrieval_version="r1"))


def run_request(svc, trace_id="t1", finish=True, fail_span=False):
    svc.start_trace(trace_id, "private question", "coll_1", None, ExecutionMode.SYNC)
    svc.start_span(trace_id, "guardrail_input")
    svc.end_span(trace_id, "guardrail_input", {"action": "allow", "reason": "ok", "stage": "input"})
    svc.start_span(trace_id, "retrieval")
    svc.end_span(trace_id, "retrieval", {"chunk_count": 3, "top_k": 20, "fallbacks": ["bm25_timeout"] if fail_span else [],
                                          "timings_ms": {"query_embedding": 50.0, "bm25_search": 900.0}, "counts": {}})
    svc.start_span(trace_id, "generation")           # left open unless the request finishes
    if finish:
        svc.end_span(trace_id, "generation", {"answer": "secret answer", "prompt": "secret prompt"})
        return svc.finalize_trace(trace_id, answer="secret answer", blocked=False)


# ─── finalize → stage records ────────────────────────────────────────────────────────────────────────────

def test_finalize_hands_the_trace_to_diagnostics_with_tenant_and_stage_records(service, tracker):
    run_request(service, "t1", fail_span=True)
    assert len(tracker.payloads) == 1
    p = tracker.payloads[0]
    assert p["tenant_id"] == "tenant_x" and p["summary"]["trace_id"] == "t1"
    stages = {s["stage"]: s for s in p["stages"]}
    assert stages["sparse_retrieval"]["status"] == "failed" and stages["retrieval"]["status"] == "degraded"
    assert p["summary"]["status"] == "degraded" and p["summary"]["terminal"] == "completed"
    assert "private question" not in str(p) and "secret answer" not in str(p) and "secret prompt" not in str(p)


def test_a_failure_in_diagnostics_never_fails_the_request(service, monkeypatch):
    import app.diagnostics.recorder as recorder

    monkeypatch.setattr(recorder, "record_trace", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    trace = run_request(service, "t1")
    assert trace.answer == "secret answer" and service.metadata_store.get_trace("t1") is not None


def test_a_tracker_that_raises_is_contained(service, monkeypatch):
    import app.telemetry.tracker as tracker_module

    bad = SimpleNamespace(track_diagnostic=lambda p: (_ for _ in ()).throw(RuntimeError("queue exploded")))
    monkeypatch.setattr(tracker_module, "get_tracker", lambda: bad)
    assert run_request(service, "t1").trace_id == "t1"


def test_diagnostics_can_be_switched_off(service, tracker, monkeypatch):
    import app.diagnostics.recorder as recorder

    monkeypatch.setattr(recorder, "get_diag_settings", lambda: SimpleNamespace(enabled=False, cold_requests=3))
    run_request(service, "t1")
    assert tracker.payloads == []


def test_telemetry_that_is_not_running_drops_and_counts_instead_of_raising():
    from app.telemetry.tracker import TelemetryTracker

    t = TelemetryTracker(settings=SimpleNamespace(telemetry_enabled=True, telemetry_queue_size=10, environment="t", app_version="1",
                                                  telemetry_batch_size=10, telemetry_flush_interval=1.0))
    t.track_diagnostic({"summary": {"trace_id": "x"}})
    assert t.dropped_count == 1


# ─── abort: requests that die ───────────────────────────────────────────────────────────────────────────────

def test_aborting_an_in_flight_trace_records_the_failed_stage_without_creating_a_chat_trace(service, tracker):
    run_request(service, "t1", finish=False)
    assert service.is_active("t1")
    service.abort_trace("t1", "TimeoutError")
    assert not service.is_active("t1")
    p = tracker.payloads[0]
    gen = next(s for s in p["stages"] if s["stage"] == "generation")
    assert gen["status"] == "failed" and gen["fallback_reason"] == "span_not_closed" and gen["end_ts"] is None
    assert p["summary"]["status"] == "failed" and p["summary"]["failed_stage"] == "generation"
    assert p["summary"]["terminal"] == "aborted" and p["summary"]["abort_reason"] == "TimeoutError"
    assert service.metadata_store.get_trace("t1") is None          # no answer exists: not a row in the chat-trace table


def test_abort_is_idempotent_and_never_overrides_a_finalized_trace(service, tracker):
    run_request(service, "done")
    assert service.abort_trace("done", "late") is None and len(tracker.payloads) == 1
    run_request(service, "x", finish=False)
    assert service.abort_trace("x", "A") is not None and service.abort_trace("x", "B") is None
    assert len(tracker.payloads) == 2 and service.abort_trace("never-started") is None


def test_a_cancelled_abort_is_recorded_as_cancelled(service, tracker):
    run_request(service, "t1", finish=False)
    service.abort_trace("t1", "client_disconnect", cancelled=True)
    p = tracker.payloads[0]
    assert next(s for s in p["stages"] if s["stage"] == "generation")["status"] == "cancelled"
    assert p["summary"]["status"] == "failed" or p["summary"]["status"] == "cancelled"
    assert p["summary"]["terminal"] == "cancelled"


def test_the_middleware_aborts_a_trace_when_the_handler_raises(service, tracker, monkeypatch):
    from app.telemetry import context as ctx
    from app.telemetry.middleware import TelemetryMiddleware
    from app.telemetry.tracker import TelemetryTracker

    monkeypatch.setattr(obs_module, "_observability_service", service)
    app = FastAPI()
    app.add_middleware(TelemetryMiddleware, tracker=SimpleNamespace(
        track_request=lambda **k: None, track_event=lambda *a, **k: None, track_error=lambda *a, **k: None,
        track_exception=lambda *a, **k: None))

    @app.get("/boom")
    def boom():
        run_request(service, "boom1", finish=False)
        ctx.set_trace_id("boom1")
        raise RuntimeError("the pipeline died")

    @app.get("/http503")
    def http503():
        run_request(service, "h503", finish=False)
        ctx.set_trace_id("h503")
        raise HTTPException(status_code=503, detail="down")

    @app.get("/async-ok")
    def async_ok():
        run_request(service, "async1", finish=False)       # a 200 whose evaluation finishes in a background task
        ctx.set_trace_id("async1")
        return {"ok": True}

    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/boom").status_code == 500
    assert client.get("/http503").status_code == 503
    assert client.get("/async-ok").status_code == 200
    reasons = {p["summary"]["trace_id"]: p["summary"]["abort_reason"] for p in tracker.payloads}
    assert reasons == {"boom1": "RuntimeError", "h503": "http_503"}
    assert service.is_active("async1")                     # untouched: it is finalised later by the background task


# ─── concurrency / multi-worker trace consistency ───────────────────────────────────────────────────────────────────

def test_concurrent_requests_each_get_their_own_consistent_record(service, tracker):
    n = 40
    errors = []

    def one(i):
        try:
            run_request(service, f"c{i}", fail_span=(i % 4 == 0))
        except Exception as exc:       # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=one, args=(i,)) for i in range(n)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and len(tracker.payloads) == n
    ids = [p["summary"]["trace_id"] for p in tracker.payloads]
    assert len(set(ids)) == n
    degraded = {p["summary"]["trace_id"] for p in tracker.payloads if p["summary"]["status"] == "degraded"}
    assert degraded == {f"c{i}" for i in range(n) if i % 4 == 0}
    assert all(p["summary"]["concurrency"] >= 1 for p in tracker.payloads)
    assert service._start_meta == {} and service._active_traces == {}      # nothing leaks


def test_the_start_ordinal_marks_a_workers_first_requests_cold(service, tracker):
    for i in range(5):
        run_request(service, f"o{i}")
    colds = [p["summary"]["cold"] for p in tracker.payloads]
    assert colds == [True, True, True, False, False]           # DIAG_COLD_REQUESTS defaults to 3


# ─── Langfuse status ─────────────────────────────────────────────────────────────────────────────────────────────────────

def test_langfuse_level_reflects_stage_status():
    assert _langfuse_status("generation", {"answer": "x"}) == {}
    degraded = _langfuse_status("rerank", {"status": "degraded", "fallbacks": ["rerank_timeout"]})
    assert degraded["level"] == "WARNING" and "rerank_timeout" in degraded["status_message"]
    failed = _langfuse_status("generation", {"error": "model down"})
    assert failed["level"] == "ERROR"


def test_end_span_sends_level_and_status_to_langfuse_without_breaking_when_it_raises(tmp_path):
    calls = []

    class Obs:
        def __init__(self, fail=False):
            self.fail = fail

        def start_observation(self, **k):
            return Obs(self.fail)

        def update(self, **k):
            calls.append(k)
            if self.fail:
                raise RuntimeError("langfuse down")

        def end(self):
            pass

        def score_trace(self, **k):
            pass

    class Client:
        def create_trace_id(self, seed=None):
            return "lf-" + str(seed)

        def start_observation(self, **k):
            return Obs()

    import langfuse.types  # noqa: F401  (start_trace imports TraceContext)

    svc = ObservabilityService(str(tmp_path / "t.jsonl"), MemStore(), langfuse_client=Client(),
                               settings=SimpleNamespace(trace_redact=False, langfuse_capture_content=True))
    svc.start_trace("lf1", "q", "c", None, ExecutionMode.SYNC)
    svc.start_span("lf1", "rerank")
    svc.end_span("lf1", "rerank", {"status": "degraded", "fallbacks": ["rerank_timeout"]})
    assert any(c.get("level") == "WARNING" for c in calls)
    # a Langfuse outage must not break span handling
    svc._lf_spans["lf1"]["generation"] = Obs(fail=True)
    svc.start_span("lf1", "generation")
    svc._lf_spans["lf1"]["generation"] = Obs(fail=True)
    svc.end_span("lf1", "generation", {"error": "x"})


# ─── ledger retry time + redis access stats ──────────────────────────────────────────────────────────────────────────────────

def test_ledger_records_retry_time_separately_from_queue_time():
    from app.core.llm_client import _finish_record
    from app.core.llm_ledger import CallRecord, get_ledger

    get_ledger().reset()
    rec = CallRecord(purpose="rerank", model="m", stream=False, trace_id="lt", started_at=time.time())
    t0 = time.perf_counter() - 1.0
    _finish_record(rec, t0, t0 + 0.05, {"attempts": 3, "slept_s": 0.4}, "text")
    assert rec.retry_ms == pytest.approx(400.0)
    assert rec.queue_ms == pytest.approx(450.0, abs=2.0)           # queue_ms still includes the back-off (unchanged contract)
    assert rec.attempts == 3
    assert get_ledger().for_trace("lt")[0]["retry_ms"] == pytest.approx(400.0)


def _llm_cache_get(client_fn, default=None):
    """Stands in for a real caller: the access is labelled with THIS function's name, with no argument."""
    from app.core import redis_client

    return redis_client.safely(client_fn, default=default)


def test_redis_access_is_measured_per_caller_without_changing_the_call_signature(monkeypatch):
    from app.core import redis_client

    redis_client.reset_for_tests()
    monkeypatch.setattr(redis_client, "get_redis", lambda: object())
    assert _llm_cache_get(lambda r: "v") == "v"
    assert _llm_cache_get(lambda r: (_ for _ in ()).throw(ConnectionError("down")), default="d") == "d"
    redis_client.stats().lookup("llm_cache", True)
    redis_client.stats().lookup("llm_cache", False)
    redis_client.stats().lookup("llm_cache", False)
    snap = redis_client.stats().snapshot()
    (name, op), = [(k, v) for k, v in snap["ops"].items() if k.endswith("_llm_cache_get")]
    assert name.startswith("test_diagnostics_integration.")
    assert op["calls"] == 2 and op["errors"] == 1 and op["error_rate"] == 0.5 and op["p50_ms"] is not None
    assert snap["lookups"]["llm_cache"] == {"hits": 1, "misses": 2, "hit_rate": 0.3333}
    redis_client.reset_for_tests()


def test_a_test_double_of_safely_with_the_original_signature_still_works(monkeypatch):
    """Regression: an earlier version added an `op=` keyword, which broke every caller/double that uses
    the original (fn, default) signature."""
    from app.core import rate_limit, redis_client

    monkeypatch.setattr(redis_client, "safely", lambda fn, default=None: default)
    lim = rate_limit.SharedWindowLimiter("ip", limit=2, window_seconds=60)
    assert [lim.hit("x")[0] for _ in range(3)] == [True, True, False]


def test_redis_calls_skipped_while_cooling_down_are_counted_only_when_redis_is_configured(monkeypatch):
    from app.core import redis_client
    from app.core.config import get_settings

    redis_client.reset_for_tests()
    monkeypatch.setattr(redis_client, "get_redis", lambda: None)
    monkeypatch.setattr(get_settings(), "redis_url", "", raising=False)
    _llm_cache_get(lambda r: 1)
    assert redis_client.stats().snapshot()["ops"] == {}                  # not configured: nothing to report
    monkeypatch.setattr(get_settings(), "redis_url", "redis://down:6379/0", raising=False)
    _llm_cache_get(lambda r: 1)
    (op,) = [v for k, v in redis_client.stats().snapshot()["ops"].items() if k.endswith("_llm_cache_get")]
    assert op["skipped_down"] == 1
    monkeypatch.setattr(get_settings(), "redis_url", "", raising=False)
    redis_client.reset_for_tests()


def test_a_bare_observability_instance_and_a_fake_service_do_not_break_the_reaper_or_the_stream_handler():
    obj = ObservabilityService.__new__(ObservabilityService)
    obj._lock = threading.Lock()
    obj._active_traces = {}
    obj._lf_roots = {}
    obj._lf_spans = {}
    obj._reap_abandoned_locked()          # no _start_meta attribute: must not raise


# ─── the shared trace id (join key between the request row, the stage records and Langfuse) ─────────────────────────────────

@pytest.mark.parametrize("sync_handler", [True, False])
def test_a_trace_id_set_in_the_handler_reaches_the_request_row_and_the_response_header(sync_handler):
    """Regression: the middleware used to read the trace id from a ContextVar the handler set in a different
    task/thread context, so telemetry_requests.trace_id was NULL for every request (274 of 274 on the
    reference deployment) and the request could not be joined to its trace."""
    from app.telemetry import context as ctx
    from app.telemetry.middleware import TelemetryMiddleware

    seen = {}
    app = FastAPI()
    app.add_middleware(TelemetryMiddleware, tracker=SimpleNamespace(
        track_request=lambda **k: seen.update(k), track_event=lambda *a, **k: None, track_error=lambda *a, **k: None,
        track_exception=lambda *a, **k: None))

    if sync_handler:
        @app.get("/x")
        def handler():
            ctx.set_trace_id("trace_abc")
            return {"ok": True}
    else:
        @app.get("/x")
        async def handler():
            ctx.set_trace_id("trace_abc")
            return {"ok": True}

    @app.get("/none")
    def none_handler():
        return {"ok": True}

    client = TestClient(app)
    r = client.get("/x")
    assert seen["trace_id"] == "trace_abc" and r.headers.get("X-Trace-Id") == "trace_abc"
    seen.clear()
    client.get("/none")
    assert seen["trace_id"] is None                       # a request with no pipeline has no trace id
    client.get("/x")
    seen.clear()
    client.get("/none")
    assert seen["trace_id"] is None                       # and one request's id never leaks into the next


def test_concurrent_requests_do_not_share_trace_ids():
    from app.telemetry import context as ctx
    from app.telemetry.middleware import TelemetryMiddleware

    seen = {}
    lock = threading.Lock()

    def record(**k):
        with lock:
            seen[k["request_id"]] = k["trace_id"]

    app = FastAPI()
    app.add_middleware(TelemetryMiddleware, tracker=SimpleNamespace(
        track_request=record, track_event=lambda *a, **k: None, track_error=lambda *a, **k: None, track_exception=lambda *a, **k: None))

    @app.get("/t/{n}")
    def handler(n: int):
        ctx.set_trace_id(f"trace_{n}")
        time.sleep(0.02)
        return {"n": n, "trace": ctx.get_trace_id()}

    client = TestClient(app)
    results, errors = {}, []

    def hit(n):
        try:
            results[n] = client.get(f"/t/{n}")
        except Exception as exc:       # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=hit, args=(n,)) for n in range(20)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert all(results[n].headers["X-Trace-Id"] == f"trace_{n}" and results[n].json()["trace"] == f"trace_{n}" for n in range(20))
    assert sorted(seen.values()) == sorted(f"trace_{n}" for n in range(20))
