"""Retention (nothing grows forever by accident) and privacy (content stays out of
stored traces and Langfuse when asked)."""
import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import audit
from app.audit import service as audit_service
from app.core import privacy
from app.db.metadata_store import MetadataStore
from app.db.sql import Base
from app.models.schemas import ExecutionMode
from app.services import retention
from app.services.observability.observability_service import ObservabilityService
from app.services.summarization.summary_cache import SummaryCache, purge_cache_older_than

DAY = 86400.0


# -- retention: files and stores --------------------------------------------------

def _line(created_at, tag):
    return json.dumps({"trace_id": tag, "created_at": created_at, "query": "q"}) + "\n"


def test_the_jsonl_trace_log_keeps_recent_lines_and_unparseable_ones(tmp_path):
    log = tmp_path / "traces.jsonl"
    now = time.time()
    log.write_text(
        _line(now - 100 * DAY, "old1") + _line(now - 2 * DAY, "recent") + "this is not json\n"
        + _line(now - 90 * DAY, "old2"), encoding="utf-8",
    )
    removed = retention.purge_jsonl_before(log, now - 30 * DAY)
    assert removed == 2
    kept = log.read_text(encoding="utf-8")
    assert "recent" in kept and "this is not json" in kept and "old1" not in kept and "old2" not in kept
    assert retention.purge_jsonl_before(tmp_path / "missing.jsonl", now) == 0


def test_traces_and_the_embedding_cache_are_pruned_by_age(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    now = time.time()
    with store._lock_conn() as conn:
        for tid, age in (("t_old", 100), ("t_new", 1)):
            conn.execute(
                "INSERT INTO traces (trace_id, query, collection_id, mode, created_at, spans_json) "
                "VALUES (?, 'q', 'c', 'sync', ?, '{}')", (tid, now - age * DAY),
            )
        for h, age in (("old", 100), ("new", 1)):
            conn.execute(
                "INSERT INTO embedding_cache VALUES (?, 'v1', '[]', ?)", (h, now - age * DAY),
            )
    assert store.delete_traces_before(now - 30 * DAY) == 1
    assert store.delete_embedding_cache_before(now - 30 * DAY) == 1
    with store._lock_conn() as conn:
        assert [r[0] for r in conn.execute("SELECT trace_id FROM traces")] == ["t_new"]
        assert [r[0] for r in conn.execute("SELECT text_hash FROM embedding_cache")] == ["new"]


def test_summary_cache_retention_keeps_finished_summaries_and_open_failures(tmp_path):
    cache = SummaryCache(tmp_path / "c.db")
    now = time.time()
    cache.put("k_old", "m", "old call")
    cache.put("k_new", "m", "new call")
    cache.put_document_summary("doc_1", "book", "", "THE FINISHED SUMMARY")
    fid = cache.add_failure(doc_id="doc_1", level="map", system="s", user="u", max_tokens=10, error="boom")
    cache._conn.execute("UPDATE summary_calls SET created_at = ? WHERE key = 'k_old'", (now - 100 * DAY,))
    cache._conn.execute("UPDATE summary_failures SET ts = ? WHERE id = ?", (now - 100 * DAY, fid))
    cache._conn.commit()
    assert cache.purge_older_than(now - 30 * DAY) == 1               # the old CALL only
    assert cache.get("k_old") is None and cache.get("k_new") == "new call"
    assert [f["id"] for f in cache.list_failures("doc_1")] == [fid]   # still unresolved: kept
    assert cache.list_document_summaries("doc_1")[0]["summary"] == "THE FINISHED SUMMARY"
    cache.resolve_failure(fid)
    assert cache.purge_older_than(now - 30 * DAY) == 1               # now resolved AND old: goes
    assert purge_cache_older_than(tmp_path / "nonexistent.db", now) == 0
    assert not (tmp_path / "nonexistent.db").exists()                 # and it was not created


def test_every_window_defaults_to_forever_and_the_scheduler_says_so(tmp_path, caplog):
    s = SimpleNamespace()
    assert retention.run_retention(s) == {}                          # nothing configured, nothing touched
    assert len(retention.unbounded_stores(s)) == 6
    with caplog.at_level("INFO"):
        retention.RetentionScheduler(SimpleNamespace(retention_interval_hours=1)).start()
    assert "No retention window set for" in caplog.text and "traces" in caplog.text


def test_the_scheduler_applies_every_configured_window_and_survives_a_failing_store(tmp_path, monkeypatch):
    now = time.time()
    log = tmp_path / "traces.jsonl"
    log.write_text(_line(now - 99 * DAY, "old") + _line(now, "new"), encoding="utf-8")
    store = MetadataStore(str(tmp_path / "meta.db"))
    monkeypatch.setattr("app.db.metadata_store.get_metadata_store", lambda: store)
    settings = SimpleNamespace(
        trace_retention_days=30, trace_log_path=str(log), summary_cache_retention_days=30,
        summary_cache_path=str(tmp_path / "boom" / "x.db"), embedding_cache_retention_days=30,
    )
    # the summary store blows up; traces and embeddings must still be pruned
    monkeypatch.setattr(
        "app.services.summarization.summary_cache.purge_cache_older_than",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk error")),
    )
    result = retention.run_retention(settings, now=now)
    assert result["summary_cache"] == -1                              # failed, reported, not fatal
    assert result["traces"] >= 1 and "embedding_cache" in result
    assert "old" not in log.read_text(encoding="utf-8")


# -- retention: the audit log ------------------------------------------------------

@pytest.fixture
def audit_db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(audit_service, "session_scope", lambda: factory())
    monkeypatch.setattr("app.core.config.get_settings", lambda: SimpleNamespace(audit_enabled=True, trusted_proxies=""))
    yield factory
    engine.dispose()


def _seed_audit(factory, n=6, old=3):
    actor = SimpleNamespace(user_id="u1", role="admin", tenant_id="t")
    for i in range(n):
        audit.record("document.upload", actor=actor, target_id=f"d{i}")
    with factory() as s:      # age the first `old` rows
        s.execute(text("UPDATE audit_events SET ts = :t WHERE id <= :n"),
                  {"t": (datetime.now(timezone.utc) - timedelta(days=400)).replace(tzinfo=None), "n": old})
        s.commit()


def test_a_legitimate_audit_purge_still_verifies(audit_db):
    _seed_audit(audit_db)
    removed = audit.purge_before(datetime.now(timezone.utc) - timedelta(days=365))
    assert removed == 3
    events = audit.query_events(limit=50)
    assert [e["action"] for e in events][0] == "audit.retention"      # the purge itself is on the record
    assert events[0]["detail"]["pruned"] == 3 and events[0]["actor_type"] == "system"
    result = audit.verify_chain()
    assert result["ok"] is True and result["pruned_before"] is True


def test_deleting_the_oldest_audit_rows_without_a_retention_record_is_caught(audit_db):
    _seed_audit(audit_db)
    with audit_db() as s:                                              # someone quietly erases history
        s.execute(text("DELETE FROM audit_events WHERE id <= 3"))
        s.commit()
    result = audit.verify_chain()
    assert result["ok"] is False
    assert "without a retention record" in result["first_break"]["reason"]


def test_the_newest_audit_row_is_never_pruned(audit_db):
    audit.record("a", actor=SimpleNamespace(user_id="u"), target_id="1")
    # A cutoff in the future makes this row "old", without editing it (editing a
    # row is exactly what the chain exists to catch).
    assert audit.purge_before(datetime.now(timezone.utc) + timedelta(days=1)) == 0   # the head stays
    assert audit.verify_chain()["ok"] is True


# -- privacy ------------------------------------------------------------------------

QUESTION = "What is the salary of employee 4471 in the Berlin office?"


def test_redaction_keeps_a_matchable_hash_and_length_but_not_the_text():
    on = SimpleNamespace(trace_redact=True)
    shown = privacy.protect_text(QUESTION, on)
    assert "salary" not in shown and "4471" not in shown
    assert f"len={len(QUESTION)}" in shown
    assert shown == privacy.protect_text(QUESTION, on)                 # same text, same marker
    assert privacy.protect_text(QUESTION, SimpleNamespace(trace_redact=False)) == QUESTION


def test_content_keys_are_redacted_at_any_depth_but_numbers_and_ids_are_left_alone():
    on = SimpleNamespace(trace_redact=True)
    data = {"answer": "secret answer", "chunk_count": 5, "nested": {"prompt": "secret prompt", "model": "m"},
            "items": [{"text": "secret chunk"}, {"score": 0.4}]}
    out = privacy.protect_span_data(data, on)
    blob = json.dumps(out)
    assert "secret" not in blob
    assert out["chunk_count"] == 5 and out["nested"]["model"] == "m" and out["items"][1]["score"] == 0.4
    assert privacy.protect_span_data(data, SimpleNamespace(trace_redact=False)) is data


def test_langfuse_can_be_denied_content_without_redacting_the_local_trace():
    s = SimpleNamespace(trace_redact=False, langfuse_capture_content=False)
    assert privacy.for_langfuse(QUESTION, s) == privacy.NOT_CAPTURED
    assert "secret" not in json.dumps(privacy.span_data_for_langfuse({"answer": "secret"}, s))
    assert privacy.for_langfuse(QUESTION, SimpleNamespace(trace_redact=False, langfuse_capture_content=True)) == QUESTION


class _FakeLangfuse:
    """Records everything it is sent, so a test can prove what left the process."""
    def __init__(self):
        self.sent = []

    def create_trace_id(self, seed): return "lf-" + seed

    def start_observation(self, **kw):
        self.sent.append(kw)
        return self

    def update(self, **kw): self.sent.append(kw)
    def end(self): pass


def _service(tmp_path, **settings):
    store = MetadataStore(str(tmp_path / "meta.db"))
    cfg = SimpleNamespace(trace_redact=False, langfuse_capture_content=True, **settings)
    svc = ObservabilityService(
        settings=cfg, metadata_store=store, trace_log_path=str(tmp_path / "t.jsonl"),
        langfuse_client=None,
    )
    return svc, store


def _run_one_traced_request(svc):
    svc.start_trace("trace_1", QUESTION, "col", None, ExecutionMode.SYNC)
    svc.start_span("trace_1", "generation")
    svc.end_span("trace_1", "generation", {"answer": "Berlin salary is 91,000", "prompt": QUESTION, "chunks": 3})
    svc.finalize_trace("trace_1", answer="Berlin salary is 91,000", blocked=False)


def test_by_default_traces_keep_full_content_as_before(tmp_path):
    svc, store = _service(tmp_path)
    _run_one_traced_request(svc)
    assert "Berlin salary" in (tmp_path / "t.jsonl").read_text(encoding="utf-8")


def test_with_redaction_neither_the_trace_store_nor_the_jsonl_log_contain_the_text(tmp_path):
    svc, store = _service(tmp_path)
    svc.settings.trace_redact = True
    _run_one_traced_request(svc)
    logged = (tmp_path / "t.jsonl").read_text(encoding="utf-8")
    with store._lock_conn() as conn:
        stored = json.dumps([dict(r) for r in conn.execute("SELECT * FROM traces")])
    for blob in (logged, stored):
        assert "salary" not in blob and "Berlin" not in blob and "91,000" not in blob
        assert "[redacted" in blob
    assert '"chunks":3' in logged.replace(" ", "")                    # the shape survives for debugging


def test_the_question_never_appears_in_the_generation_info_log(tmp_path, caplog):
    import inspect
    from app.services.generation import generation_service

    src = inspect.getsource(generation_service)
    assert 'logger.info("Generating answer for query' not in src      # the old line logged the question at INFO
