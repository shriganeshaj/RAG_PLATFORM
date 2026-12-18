"""Persistence, tenant isolation, idempotence and multi-worker consistency of the diagnostics store."""
import threading
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.diagnostics import queries, store
from app.diagnostics.derive import TraceMeta, derive
from app.diagnostics.models import DiagModelCall, DiagStage, DiagTrace
from app.diagnostics.queries import Scope
from app.telemetry.tracker import TelemetryTracker
from tests.diag_helpers import T0, call, healthy_trace

WIDE = (datetime(2000, 1, 1, tzinfo=timezone.utc), datetime(2100, 1, 1, tzinfo=timezone.utc))


@pytest.fixture
def db(tmp_path):
    from app.db.sql import init_db, reset_for_tests, session_scope

    reset_for_tests(f"sqlite:///{tmp_path / 'diag.db'}")
    init_db()
    with session_scope() as s:
        yield s


def payload(trace_id="t1", tenant="ta", collection="coll_a", meta=None, calls=None, **trace_kw):
    tr = healthy_trace(trace_id, collection, **trace_kw)
    d = derive(tr, calls if calls is not None else [call("generation", ttft_ms=250.0), call("rerank", queue_ms=30.0)],
               meta or TraceMeta(tenant_id=tenant, worker_id="w1"))
    return {"summary": d.summary, "stages": [s.as_dict() for s in d.stages], "calls": d.calls, "tenant_id": tenant}


def count(db, model, **where):
    stmt = select(func.count()).select_from(model)
    for k, v in where.items():
        stmt = stmt.where(getattr(model, k) == v)
    return db.scalar(stmt)


# ─── idempotence ────────────────────────────────────────────────────────────────────────────────────────

def test_writing_the_same_trace_twice_leaves_one_row_per_stage(db):
    store.write_batch(db, [payload()])
    n_stages = count(db, DiagStage, trace_id="t1")
    store.write_batch(db, [payload()])
    assert count(db, DiagTrace) == 1
    assert count(db, DiagStage, trace_id="t1") == n_stages
    assert count(db, DiagModelCall, trace_id="t1") == 2


def test_a_later_write_replaces_a_stage_instead_of_duplicating_it(db):
    store.write_batch(db, [payload()])
    bad = healthy_trace("t1", "coll_a")
    bad.spans["evaluation"].data = {"metrics": {"evaluation_status": "failed", "evaluation_error": "judge_unparseable"}}
    d = derive(bad, [], TraceMeta(tenant_id="ta"))
    store.write_batch(db, [{"summary": d.summary, "stages": [s.as_dict() for s in d.stages], "calls": [], "tenant_id": "ta"}])
    ev = db.scalars(select(DiagStage).where(DiagStage.trace_id == "t1", DiagStage.stage == "evaluation")).all()
    assert len(ev) == 1 and ev[0].status == "failed" and ev[0].fallback_reason == "judge_unparseable"
    assert db.get(DiagTrace, "t1").status == "degraded"
    assert count(db, DiagModelCall, trace_id="t1") == 2          # an empty ledger on the second write does not erase the first


def test_a_completed_record_is_not_downgraded_by_a_stale_abort(db):
    store.write_batch(db, [payload()])
    aborted = healthy_trace("t1", "coll_a")
    aborted.spans["generation"].end_ts = None
    d = derive(aborted, [], TraceMeta(tenant_id="ta", terminal="aborted", abort_reason="TimeoutError"))
    store.write_batch(db, [{"summary": d.summary, "stages": [], "calls": [], "tenant_id": "ta"}])
    row = db.get(DiagTrace, "t1")
    assert row.terminal == "completed" and row.status == "success"


def test_one_malformed_record_does_not_drop_the_rest_of_the_batch(db):
    store.write_batch(db, [{"summary": {"trace_id": "bad"}}, payload("good")])
    assert db.get(DiagTrace, "good") is not None and db.get(DiagTrace, "bad") is None


# ─── request-completion stamp → request_ms + response_delivery ──────────────────────────────────────────────

def _end(offset):
    return datetime.fromtimestamp(T0 + offset, tz=timezone.utc)


def test_request_stamp_after_the_trace_sets_request_ms_and_derives_delivery(db):
    store.write_batch(db, [payload()])
    assert store.stamp_request(db, "t1", 4600.0, _end(4.6))
    db.commit()
    assert db.get(DiagTrace, "t1").request_ms == 4600.0
    d = db.scalars(select(DiagStage).where(DiagStage.trace_id == "t1", DiagStage.stage == "response_delivery")).one()
    assert d.ts_basis == "derived" and d.duration_ms == pytest.approx(600.0, abs=1.0)     # last stage ended at 4.0 s


def test_request_row_written_before_the_trace_is_applied_when_the_trace_arrives(db):
    from app.telemetry.models import TelemetryRequest

    db.add(TelemetryRequest(request_id="r1", trace_id="t1", endpoint="/api/chat", method="POST", status_code=200,
                            latency_ms=4600.0, timestamp=_end(4.6)))
    db.commit()
    store.write_batch(db, [payload()])
    assert db.get(DiagTrace, "t1").request_ms == 4600.0
    assert count(db, DiagStage, trace_id="t1", stage="response_delivery") == 1


def test_stamping_an_unknown_trace_is_a_noop_that_reports_false(db):
    assert store.stamp_request(db, "nope", 10.0, _end(1)) is False


def test_stages_that_ended_after_the_request_do_not_count_as_delivery_time(db):
    store.write_batch(db, [payload()])         # evaluation ends at 4.0
    store.stamp_request(db, "t1", 3200.0, _end(3.2))      # async mode: the response left at 3.2 s, evaluation finished later
    db.commit()
    d = db.scalars(select(DiagStage).where(DiagStage.trace_id == "t1", DiagStage.stage == "response_delivery")).one()
    assert d.start_ts == pytest.approx(T0 + 3.11, abs=0.001)        # guardrail_output ended last inside the request
    assert d.duration_ms == pytest.approx(90.0, abs=1.0)


def test_restamping_replaces_delivery_rather_than_stacking_it(db):
    store.write_batch(db, [payload()])
    store.stamp_request(db, "t1", 4600.0, _end(4.6))
    store.stamp_request(db, "t1", 4700.0, _end(4.7))
    db.commit()
    assert count(db, DiagStage, trace_id="t1", stage="response_delivery") == 1


# ─── tenant and collection confinement ────────────────────────────────────────────────────────────────────────

@pytest.fixture
def two_tenants(db):
    store.write_batch(db, [payload("a1", "tenant_a", "coll_a1"), payload("a2", "tenant_a", "coll_a2"),
                           payload("b1", "tenant_b", "coll_b1")])
    return db


def ids(rows):
    return sorted({r["trace_id"] if isinstance(r, dict) else r.trace_id for r in rows})


def test_a_tenant_scope_sees_only_its_own_stage_rows_and_traces(two_tenants):
    db = two_tenants
    assert ids(queries.stage_rows(db, Scope(tenant_id="tenant_a"), *WIDE)) == ["a1", "a2"]
    assert ids(queries.trace_rows(db, Scope(tenant_id="tenant_b"), *WIDE)) == ["b1"]
    assert ids(queries.trace_rows(db, Scope(tenant_id=None), *WIDE)) == ["a1", "a2", "b1"]       # platform


def test_collection_confinement_narrows_a_tenant_to_the_knowledge_bases_it_may_read(two_tenants):
    db = two_tenants
    only_a1 = Scope(tenant_id="tenant_a", collection_ids=("coll_a1",))
    assert ids(queries.trace_rows(db, only_a1, *WIDE)) == ["a1"]
    assert ids(queries.stage_rows(db, only_a1, *WIDE)) == ["a1"]
    nothing = Scope(tenant_id="tenant_a", collection_ids=())
    assert queries.trace_rows(db, nothing, *WIDE) == [] and queries.stage_rows(db, nothing, *WIDE) == []
    assert ids(queries.trace_rows(db, Scope(tenant_id="tenant_a", collection_id="coll_a2"), *WIDE)) == ["a2"]


def test_a_collection_filter_cannot_widen_beyond_the_tenant(two_tenants):
    db = two_tenants
    assert queries.trace_rows(db, Scope(tenant_id="tenant_a", collection_id="coll_b1"), *WIDE) == []


def test_trace_detail_outside_the_scope_is_indistinguishable_from_missing(two_tenants):
    db = two_tenants
    assert queries.trace_detail(db, Scope(tenant_id="tenant_b"), "a1") is None
    assert queries.trace_detail(db, Scope(tenant_id="tenant_b"), "does-not-exist") is None
    assert queries.trace_detail(db, Scope(tenant_id="tenant_a", collection_ids=("coll_a2",)), "a1") is None
    detail = queries.trace_detail(db, Scope(tenant_id="tenant_a"), "a1")
    assert detail["trace"]["trace_id"] == "a1" and detail["stages"] and detail["model_calls"]


def test_model_call_stats_and_trace_lists_are_confined_too(two_tenants):
    db = two_tenants
    a = queries.model_call_stats(db, Scope(tenant_id="tenant_a"), *WIDE)
    b = queries.model_call_stats(db, Scope(tenant_id="tenant_b"), *WIDE)
    assert a["calls"] == 4 and b["calls"] == 2
    listing = queries.list_traces(db, Scope(tenant_id="tenant_b"), *WIDE)
    assert [t["trace_id"] for t in listing["traces"]] == ["b1"] and listing["total"] == 1
    by_stage = queries.list_traces(db, Scope(tenant_id="tenant_b"), *WIDE, stage="reranking")
    assert by_stage["total"] == 0               # b1's reranking succeeded: only failed/degraded stages match


# ─── read models ──────────────────────────────────────────────────────────────────────────────────────────────

def test_stage_statistics_report_percentiles_status_counts_and_cache_rates(db):
    batch = []
    for i in range(10):
        tr = healthy_trace(f"s{i}", "coll_a")
        tr.spans["rerank"].data.update({"status": "degraded", "fallbacks": ["rerank_timeout"]} if i < 3 else {"cache_hit": i % 2 == 0})
        d = derive(tr, [], TraceMeta(tenant_id="ta"))
        batch.append({"summary": d.summary, "stages": [s.as_dict() for s in d.stages], "calls": [], "tenant_id": "ta"})
    store.write_batch(db, batch)
    rows = queries.stage_rows(db, Scope(tenant_id="ta"), *WIDE)
    st = queries.stage_statistics(rows)["reranking"]
    assert st["n"] == 10 and st["status_counts"] == {"degraded": 3, "success": 7}
    assert st["degraded_rate"] == 0.3 and st["timeout_rate"] == 0.3
    assert st["duration_ms"]["p50"] == 500.0 and st["duration_ms"]["p95"] == 500.0
    assert st["cache_hit_rate"] is not None
    health = queries.pipeline_health(queries.trace_rows(db, Scope(tenant_id="ta"), *WIDE), queries.stage_statistics(rows))
    assert health["traces"] == 10 and health["degraded_rate"] == 0.3
    assert health["top_fallbacks"][0] == {"code": "rerank_timeout", "count": 3}
    assert {"stage": "reranking", "count": 3} in health["top_degraded_stages"]
    assert health["telemetry_coverage"]["required_stage_count"] == 15


def test_split_separates_cold_from_warm_and_buckets_concurrency(db):
    batch = []
    for i in range(6):
        tr = healthy_trace(f"c{i}", "coll_a")
        tr.spans["generation"].end_ts = tr.spans["generation"].start_ts + (4.0 if i < 2 else 1.0)
        d = derive(tr, [], TraceMeta(tenant_id="ta", cold=i < 2, concurrency=1 if i < 4 else 8))
        batch.append({"summary": d.summary, "stages": [s.as_dict() for s in d.stages], "calls": [], "tenant_id": "ta"})
    store.write_batch(db, batch)
    sp = queries.stage_split(queries.stage_rows(db, Scope(tenant_id="ta"), *WIDE), "generation")
    assert sp["cold"]["n"] == 2 and sp["warm"]["n"] == 4 and sp["cold"]["p50"] > sp["warm"]["p50"]
    assert set(sp["by_concurrency"]) == {"<=1", "<=8"}


# ─── retention / deletion ────────────────────────────────────────────────────────────────────────────────────────

def test_purge_and_collection_delete_remove_stage_history(two_tenants):
    db = two_tenants
    assert store.delete_for_collection(db, "coll_a1") > 0
    db.commit()
    assert db.get(DiagTrace, "a1") is None and db.get(DiagTrace, "a2") is not None
    assert count(db, DiagStage, trace_id="a1") == 0 and count(db, DiagModelCall, trace_id="a1") == 0
    store.purge_before(db, datetime(2100, 1, 1, tzinfo=timezone.utc))
    db.commit()
    assert count(db, DiagTrace) == 0


# ─── multi-worker consistency & concurrency ───────────────────────────────────────────────────────────────────────

def test_concurrent_writers_converge_on_one_row_per_trace_and_stage(tmp_path):
    from app.db.sql import init_db, reset_for_tests, session_scope

    reset_for_tests(f"sqlite:///{tmp_path / 'mw.db'}")
    init_db()
    n_workers, per_worker = 4, 15
    errors: list[Exception] = []

    def worker(w: int):
        try:
            for i in range(per_worker):
                with session_scope() as s:
                    # every worker also re-writes a shared trace: the same trace seen by two processes
                    store.write_batch(s, [payload(f"w{w}-{i}", "ta", "coll_a", meta=TraceMeta(tenant_id="ta", worker_id=f"w{w}")),
                                          payload("shared", "ta", "coll_a", meta=TraceMeta(tenant_id="ta", worker_id=f"w{w}"))])
        except Exception as exc:       # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(w,)) for w in range(n_workers)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    with session_scope() as s:
        assert count(s, DiagTrace) == n_workers * per_worker + 1
        shared_stages = s.scalars(select(DiagStage.stage).where(DiagStage.trace_id == "shared")).all()
        assert len(shared_stages) == len(set(shared_stages))            # no duplicate stage rows
        dup = s.execute(select(DiagStage.trace_id, DiagStage.stage, func.count()).group_by(DiagStage.trace_id, DiagStage.stage)
                        .having(func.count() > 1)).all()
        assert dup == []
        workers = {r for (r,) in s.execute(select(DiagTrace.worker_id)).all()}
        assert workers == {f"w{w}" for w in range(n_workers)} | {f"w{w}" for w in range(n_workers)}


def test_the_telemetry_writer_persists_diagnostics_and_stamps_the_request(tmp_path):
    from app.core.config import get_settings
    from app.db.sql import init_db, reset_for_tests, session_scope

    reset_for_tests(f"sqlite:///{tmp_path / 'tracker.db'}")
    init_db()
    settings = get_settings()
    tracker = TelemetryTracker(settings=settings, session_factory=session_scope)
    tracker.start()
    try:
        tracker.track_diagnostic(payload("viaq"))
        tracker.track_request(request_id="r", endpoint="/api/chat", method="POST", status_code=200, latency_ms=4700.0,
                              user_id=None, session_id=None, trace_id="viaq", is_meaningful=True)
    finally:
        tracker.stop()
    with session_scope() as s:
        row = s.get(DiagTrace, "viaq")
        assert row is not None and row.request_ms == 4700.0
        assert count(s, DiagStage, trace_id="viaq", stage="response_delivery") in (0, 1)   # depends on the request end vs fixed trace time


def test_a_full_queue_drops_diagnostics_without_blocking_or_raising(tmp_path):
    from app.core.config import get_settings
    from app.db.sql import init_db, reset_for_tests, session_scope

    reset_for_tests(f"sqlite:///{tmp_path / 'full.db'}")
    init_db()
    settings = get_settings()
    tracker = TelemetryTracker(settings=settings, session_factory=session_scope)
    tracker._started = True            # accept submissions but never drain them
    tracker._queue = __import__("queue").Queue(maxsize=2)
    for i in range(5):
        tracker.track_diagnostic(payload(f"q{i}"))
    assert tracker.dropped_count == 3 and tracker._queue.qsize() == 2
