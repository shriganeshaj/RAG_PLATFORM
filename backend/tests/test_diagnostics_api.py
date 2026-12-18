"""Diagnostics API through the real app: who may reach it, tenant isolation, platform-only data, benchmark
access, baselines and alerts, and graceful behaviour when a dependency (Redis, benchmarks, telemetry) is absent."""
import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.auth.models import User
from app.core.config import get_settings
from app.db import metadata_store as metadata_store_module
from app.db.metadata_store import MetadataStore
from app.db.sql import reset_for_tests, session_scope
from app.diagnostics import reports, store as diag_store
from app.diagnostics.derive import TraceMeta, derive
from app.main import app
from app.models.schemas import Collection, Document, DocumentStatus
from app.services.observability import observability_service as obs_module
from tests.diag_helpers import call, healthy_trace, shift_trace, T0

PASSWORD = "Tr1cky-Horse-Battery-9x"
SUPER = "root@example.com"
BASE = "/api/admin/diagnostics"

GETS = ["/capabilities", "/health", "/stages", "/findings", "/alerts", "/baseline", "/traces", "/model-calls",
        "/caches", "/quality", "/benchmarks", "/benchmarks/strategies", "/thresholds", "/coverage"]
PLATFORM_ONLY = ["/benchmarks", "/benchmarks/strategies"]


@pytest.fixture
def env(monkeypatch, tmp_path):
    reset_for_tests(f"sqlite:///{tmp_path / 'diagapi.db'}")
    settings = get_settings()
    monkeypatch.setattr(settings, "jwt_secret", "test-secret-diagnostics-0123456789abcdef", raising=False)
    monkeypatch.setattr(settings, "auth_enabled", True, raising=False)
    monkeypatch.setattr(settings, "auth_admin_emails", SUPER, raising=False)
    monkeypatch.setattr(settings, "analytics_admin_token", "", raising=False)
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"), raising=False)
    monkeypatch.setattr(settings, "redis_url", "", raising=False)
    meta = MetadataStore(str(tmp_path / "meta.db"))
    monkeypatch.setattr(metadata_store_module, "_store", meta)
    monkeypatch.setattr(obs_module, "_observability_service", None)
    for tenant in ("tenant_a", "tenant_b"):
        meta.create_collection(Collection(id=f"coll_{tenant}", name=tenant, tenant_id=tenant))
        meta.create_document(Document(id=f"doc_{tenant}", collection_id=f"coll_{tenant}", filename="a.pdf",
                                      status=DocumentStatus.READY, tenant_id=tenant, pipeline_version="pv1"))
    with TestClient(app) as client:
        yield client, meta, tmp_path
    app.dependency_overrides.clear()


def make_user(client, email, role="user", tenant="tenant_a"):
    r = client.post("/api/auth/register", json={"email": email, "password": PASSWORD}, headers={"X-Token-Delivery": "body"})
    assert r.status_code == 201, r.text
    with session_scope() as db:
        user = db.query(User).filter(User.email == email).one()
        user.role, user.is_admin, user.tenant_id = role, role in ("admin", "super_admin"), tenant
        db.commit()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def seed(trace_id, tenant, age_s=60.0, *, calls=None, mutate=None):
    tr = healthy_trace(trace_id, f"coll_{tenant}")
    if mutate:
        mutate(tr)
    shift_trace(tr, time.time() - T0 - age_s)
    calls = calls if calls is not None else [call("generation", ttft_ms=200.0), call("rerank")]
    for c in calls:
        c["started_at"] = time.time() - age_s          # the ledger stamps wall-clock time
    d = derive(tr, calls, TraceMeta(tenant_id=tenant, worker_id="w1"))
    with session_scope() as s:
        diag_store.write_batch(s, [{"summary": d.summary, "stages": [x.as_dict() for x in d.stages], "calls": d.calls, "tenant_id": tenant}])


# ─── access control ────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path", GETS)
def test_anonymous_callers_get_401(env, path):
    client, *_ = env
    assert client.get(BASE + path).status_code == 401


@pytest.mark.parametrize("role", ["viewer", "user", "manager"])
@pytest.mark.parametrize("path", GETS)
def test_non_admins_get_403(env, role, path):
    client, *_ = env
    assert client.get(BASE + path, headers=make_user(client, f"{role}@example.com", role)).status_code == 403


@pytest.mark.parametrize("path", PLATFORM_ONLY)
def test_a_tenant_admin_cannot_read_platform_only_data(env, path):
    client, *_ = env
    assert client.get(BASE + path, headers=make_user(client, "adm@example.com", "admin")).status_code == 403


@pytest.mark.parametrize("path", ["/benchmarks/diagnose?name=x/y.json", "/benchmarks/compare?current=x/a.json&baseline=x/b.json"])
def test_benchmark_detail_endpoints_are_platform_only_and_anonymous_is_refused(env, path):
    client, *_ = env
    assert client.get(BASE + path).status_code == 401
    assert client.get(BASE + path, headers=make_user(client, "adm@example.com", "admin")).status_code == 403


def test_capabilities_mirror_the_server_side_rules(env):
    client, *_ = env
    tenant = client.get(BASE + "/capabilities", headers=make_user(client, "adm@example.com", "admin")).json()
    assert tenant["scope"] == "tenant" and tenant["can"]["view_process_internals"] is False
    assert tenant["can"]["view_benchmarks"] is False and tenant["can"]["pin_platform_baseline"] is False
    root = client.get(BASE + "/capabilities", headers=make_user(client, SUPER, "super_admin", "default")).json()
    assert root["scope"] == "platform" and root["can"]["view_benchmarks"] and root["can"]["pin_platform_baseline"]


# ─── tenant isolation ─────────────────────────────────────────────────────────────────────────────────────────

def test_health_and_traces_are_confined_to_the_admins_tenant(env):
    client, *_ = env
    for i in range(3):
        seed(f"a{i}", "tenant_a")
    for i in range(5):
        seed(f"b{i}", "tenant_b")
    admin_a = make_user(client, "a@example.com", "admin", "tenant_a")
    assert client.get(BASE + "/health", headers=admin_a).json()["traces"] == 3
    listing = client.get(BASE + "/traces", headers=admin_a).json()
    assert sorted(t["trace_id"] for t in listing["traces"]) == ["a0", "a1", "a2"]
    root = make_user(client, SUPER, "super_admin", "default")
    assert client.get(BASE + "/health", headers=root).json()["traces"] == 8


def test_another_tenants_trace_is_a_404_not_a_403(env):
    client, *_ = env
    seed("b0", "tenant_b")
    admin_a = make_user(client, "a@example.com", "admin", "tenant_a")
    assert client.get(BASE + "/traces/b0", headers=admin_a).status_code == 404
    assert client.get(BASE + "/traces/never-existed", headers=admin_a).status_code == 404
    assert client.get(BASE + "/traces/b0", headers=make_user(client, SUPER, "super_admin", "default")).status_code == 200


def test_filtering_by_another_tenants_collection_is_refused(env):
    client, *_ = env
    seed("b0", "tenant_b")
    admin_a = make_user(client, "a@example.com", "admin", "tenant_a")
    for path in ("/health", "/stages", "/traces", "/findings", "/model-calls", "/quality"):
        r = client.get(BASE + path + "?collection_id=coll_tenant_b", headers=admin_a)
        assert r.status_code in (403, 404), (path, r.status_code)


def test_model_call_ledger_is_tenant_scoped_and_hides_process_state_from_tenants(env):
    client, *_ = env
    seed("a0", "tenant_a")
    seed("b0", "tenant_b", calls=[call("generation"), call("judge"), call("claim_verify")])
    admin_a = make_user(client, "a@example.com", "admin", "tenant_a")
    body = client.get(BASE + "/model-calls", headers=admin_a).json()
    assert body["calls"] == 2 and body["live"]["available"] is False
    assert {g["purpose"] for g in body["groups"]} == {"generation", "rerank"}
    root = client.get(BASE + "/model-calls", headers=make_user(client, SUPER, "super_admin", "default")).json()
    assert root["calls"] == 5 and "governor" in root["live"]


def test_responses_never_contain_prompts_answers_or_question_text(env):
    client, *_ = env
    seed("a0", "tenant_a")
    admin = make_user(client, "a@example.com", "admin", "tenant_a")
    blob = "".join(client.get(BASE + p, headers=admin).text for p in ("/traces/a0", "/traces", "/health", "/stages", "/findings", "/quality"))
    for forbidden in ("SECRET PROMPT", "SECRET ANSWER", "answer text that must never be stored", "what is x"):
        assert forbidden not in blob


# ─── drill-down ────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_failed_stage_drills_down_to_its_trace_stages_calls_spans_and_hypotheses(env):
    client, *_ = env

    def break_rerank(tr):
        tr.spans["retrieval"].data["fallbacks"] = ["bm25_timeout"]
        tr.spans["rerank"].data.update({"status": "degraded", "fallbacks": ["rerank_timeout"]})

    seed("bad1", "tenant_a", mutate=break_rerank, calls=[call("rerank", outcome="timed_out", queue_ms=40.0, attempts=2)])
    seed("ok1", "tenant_a")
    admin = make_user(client, "a@example.com", "admin", "tenant_a")

    bad = client.get(BASE + "/traces?status=degraded", headers=admin).json()
    assert [t["trace_id"] for t in bad["traces"]] == ["bad1"]
    by_stage = client.get(BASE + "/traces?stage=reranking", headers=admin).json()
    assert [t["trace_id"] for t in by_stage["traces"]] == ["bad1"]

    d = client.get(BASE + "/traces/bad1", headers=admin).json()
    stages = {s["stage"]: s for s in d["stages"]}
    assert stages["reranking"]["status"] == "degraded" and stages["reranking"]["timed_out"] is True
    assert stages["sparse_retrieval"]["status"] == "failed" and stages["sparse_retrieval"]["fallback_reason"] == "bm25_timeout"
    assert d["model_calls"][0]["outcome"] == "timed_out"
    assert {h["stage"] for h in d["hypotheses"]} >= {"reranking", "sparse_retrieval"}
    assert all(h["label"] == "hypothesis" and h["investigate"] for h in d["hypotheses"])
    assert d["trace_page"] == "/traces/bad1" and "langfuse_url" in d
    assert d["trace"]["status"] == "degraded"


# ─── findings, baselines, alerts ────────────────────────────────────────────────────────────────────────────────────

def _slow_rerank(tr):
    tr.spans["rerank"].end_ts = tr.spans["rerank"].start_ts + 3.0


def test_findings_use_the_prior_window_when_nothing_is_pinned_and_flag_a_real_slowdown(env):
    client, *_ = env
    for i in range(40):
        seed(f"old{i}", "tenant_a", age_s=3600 * 30 + i)                     # previous 24 h window: fast
    for i in range(40):
        seed(f"new{i}", "tenant_a", age_s=600 + i, mutate=_slow_rerank)        # this window: rerank 6x slower
    admin = make_user(client, "a@example.com", "admin", "tenant_a")
    body = client.get(BASE + "/findings?hours=24", headers=admin).json()
    assert body["baseline"]["used"] == "prior_window"
    f = next(x for x in body["findings"] if x["rule"] == "stage_latency_regression" and x["stage"] == "reranking")
    assert f["baseline"]["ratio_p95"] > 3 and f["trace_ids"] and f["label"] == "hypothesis"
    assert not [x for x in body["findings"] if x["rule"] == "stage_latency_regression" and x["stage"] == "generation"]


def _bm25_timeout(tr):
    tr.spans["retrieval"].data["fallbacks"] = ["bm25_timeout"]


def test_every_kind_of_finding_names_the_traces_it_is_about(env):
    """Each finding must say WHICH requests it concerns (the drill-down starts there) - including the
    request-level and fallback-rate findings, which first shipped without any."""
    client, *_ = env
    for i in range(40):
        seed(f"old{i}", "tenant_a", age_s=3600 * 30 + i)
        seed(f"new{i}", "tenant_a", age_s=600 + i, mutate=_bm25_timeout)
    body = client.get(BASE + "/findings?hours=24", headers=make_user(client, "a@example.com", "admin")).json()
    regressions = [f for f in body["findings"] if f["kind"] == "regression"]
    rules = {f["rule"] for f in regressions}
    assert {"fallback_rate_increase", "request_degraded_rate_increase", "stage_degraded_rate_increase"} <= rules
    for f in regressions:
        assert f["trace_ids"], f["rule"]
        assert all(t.startswith("new") for t in f["trace_ids"])           # traces from the window, not the baseline


def test_a_small_sample_yields_no_finding_but_says_why(env):
    client, *_ = env
    for i in range(5):
        seed(f"old{i}", "tenant_a", age_s=3600 * 30 + i)
    for i in range(5):
        seed(f"new{i}", "tenant_a", age_s=600 + i, mutate=_slow_rerank)
    body = client.get(BASE + "/findings?hours=24", headers=make_user(client, "a@example.com", "admin")).json()
    assert [f for f in body["findings"] if f["kind"] == "regression"] == []
    assert any(i["verdict"] == "insufficient_data" for i in body["insufficient_data"])


def test_pinning_a_baseline_needs_a_real_account_and_is_scoped(env):
    client, *_ = env
    for i in range(35):
        seed(f"p{i}", "tenant_a", age_s=3600 + i)
    seed("other", "tenant_b", age_s=3600)
    admin_a = make_user(client, "a@example.com", "admin", "tenant_a")
    created = client.post(BASE + "/baseline", json={"name": "good week", "hours": 24 * 7}, headers=admin_a)
    assert created.status_code == 201 and created.json()["traces"] == 35        # tenant_b's trace is not in it
    assert client.get(BASE + "/baseline", headers=admin_a).json()["name"] == "good week"
    admin_b = make_user(client, "b@example.com", "admin", "tenant_b")
    assert client.get(BASE + "/baseline", headers=admin_b).json()["pinned"] is False
    findings = client.get(BASE + "/findings?hours=24", headers=admin_a).json()
    assert findings["baseline"]["used"] == "pinned" and findings["baseline"]["name"] == "good week"
    client.cookies.clear()           # registration left a session cookie in the client: this caller is anonymous
    assert client.post(BASE + "/baseline", json={"name": "x"}).status_code == 401


def test_alert_evaluation_persists_deduplicates_and_is_tenant_scoped(env):
    client, *_ = env
    for i in range(40):
        seed(f"old{i}", "tenant_a", age_s=3600 * 30 + i)
        seed(f"new{i}", "tenant_a", age_s=600 + i, mutate=_slow_rerank)
    admin_a = make_user(client, "a@example.com", "admin", "tenant_a")
    first = client.post(BASE + "/alerts/evaluate?hours=24", headers=admin_a).json()
    second = client.post(BASE + "/alerts/evaluate?hours=24", headers=admin_a).json()
    assert first["created"] >= 1 and second["created"] == 0 and second["updated"] == first["created"]
    alerts = client.get(BASE + "/alerts", headers=admin_a).json()
    assert alerts["scope"] == "tenant_a" and alerts["alerts"] and alerts["alerts"][0]["occurrences"] == 2
    admin_b = make_user(client, "b@example.com", "admin", "tenant_b")
    assert client.get(BASE + "/alerts", headers=admin_b).json()["alerts"] == []


def test_thresholds_are_exposed_and_relative(env):
    client, *_ = env
    body = client.get(BASE + "/thresholds", headers=make_user(client, "a@example.com", "admin")).json()
    assert body["effective"]["min_samples"] >= 1 and body["effective"]["latency_ratio"] > 1
    assert "not absolute" in body["note"]


# ─── cache / redis unavailable ────────────────────────────────────────────────────────────────────────────────────────

def test_caches_endpoint_works_with_redis_not_configured(env):
    client, *_ = env
    body = client.get(BASE + "/caches", headers=make_user(client, SUPER, "super_admin", "default")).json()
    assert body["process"]["redis"] == {**body["process"]["redis"], "configured": False, "reachable": None}
    assert body["process"]["scope"] == "process" and body["process"]["limits"]
    assert any(layer["name"] == "retrieval" for layer in body["process"]["layers"])


def test_an_unreachable_redis_is_reported_not_raised(env, monkeypatch):
    client, *_ = env
    from app.core import redis_client

    monkeypatch.setattr(get_settings(), "redis_url", "redis://127.0.0.1:1/0", raising=False)
    redis_client.reset_for_tests()
    root = make_user(client, SUPER, "super_admin", "default")
    body = client.get(BASE + "/caches", headers=root)
    assert body.status_code == 200
    redis = body.json()["process"]["redis"]
    assert redis["configured"] is True and redis["reachable"] is False
    assert sum(o["errors"] for o in redis["ops"].values()) >= 1
    monkeypatch.setattr(get_settings(), "redis_url", "", raising=False)
    redis_client.reset_for_tests()


def test_tenant_admins_get_avoided_work_but_not_process_counters(env):
    client, *_ = env
    seed("a0", "tenant_a")
    body = client.get(BASE + "/caches", headers=make_user(client, "a@example.com", "admin")).json()
    assert body["process"]["available"] is False and isinstance(body["avoided_work"], list)


# ─── benchmarks ────────────────────────────────────────────────────────────────────────────────────────────────────────

def _write_report(directory, name, rows):
    (directory / name).write_text(json.dumps({"label": name, "k": 5, "collection": "c", "dataset": "d",
                                              "rows": rows, "overall": {"n": len(rows), "answer_accuracy": 1.0}}), encoding="utf-8")


def _row(i, **kw):
    r = {"id": f"q{i}", "category": "factual", "answerable": True, "answer_correct": True, "answer_fact_recall": 1.0,
         "cand_fact_coverage": 1.0, "cand_n_relevant_in_corpus": 1.0, "rerank_fact_coverage": 1.0, "context_recall": 1.0}
    r.update(kw)
    return r


def test_benchmarks_list_diagnose_and_compare_for_platform_admins(env, monkeypatch):
    client, _, tmp = env
    d = tmp / "reports"
    d.mkdir()
    _write_report(d, "before.json", [_row(i) for i in range(40)])
    _write_report(d, "after.json", [_row(i, context_recall=0.0, answer_correct=False) if i % 2 == 0 else _row(i) for i in range(40)])
    monkeypatch.setattr(reports, "report_dirs", lambda: {"t": d})
    root = make_user(client, SUPER, "super_admin", "default")
    listing = client.get(BASE + "/benchmarks", headers=root).json()
    assert {r["name"] for r in listing["reports"]} == {"t/before.json", "t/after.json"}
    diag = client.get(BASE + "/benchmarks/diagnose?name=t/after.json", headers=root).json()
    assert diag["failure_classes"]["lost_between_rerank_and_context"]["count"] == 20
    cmp_ = client.get(BASE + "/benchmarks/compare?current=t/after.json&baseline=t/before.json", headers=root).json()
    assert cmp_["verdict"] == "regression" and cmp_["findings"]


def test_benchmark_names_cannot_escape_the_report_directory(env, monkeypatch):
    client, _, tmp = env
    d = tmp / "reports"
    d.mkdir()
    (tmp / "secret.json").write_text(json.dumps({"rows": [], "overall": {}}), encoding="utf-8")
    monkeypatch.setattr(reports, "report_dirs", lambda: {"t": d})
    root = make_user(client, SUPER, "super_admin", "default")
    for name in ("t/../secret.json", "../secret.json", "t/..%2fsecret.json", "nokey/x.json", "t/a b.json", "t/x.txt"):
        assert client.get(BASE + "/benchmarks/diagnose", params={"name": name}, headers=root).status_code == 404, name


def test_missing_benchmarks_are_reported_as_unavailable_not_an_error(env, monkeypatch):
    client, *_ = env
    monkeypatch.setattr(reports, "report_dirs", lambda: {})
    root = make_user(client, SUPER, "super_admin", "default")
    body = client.get(BASE + "/benchmarks", headers=root).json()
    assert body["available"] is False and body["reports"] == []
    assert client.get(BASE + "/benchmarks/strategies", headers=root).json()["available"] is False


def test_a_malformed_report_is_skipped_and_cannot_be_diagnosed(env, monkeypatch):
    client, _, tmp = env
    d = tmp / "r2"
    d.mkdir()
    (d / "broken.json").write_text("{not json", encoding="utf-8")
    (d / "norows.json").write_text(json.dumps({"overall": {}}), encoding="utf-8")
    monkeypatch.setattr(reports, "report_dirs", lambda: {"t": d})
    root = make_user(client, SUPER, "super_admin", "default")
    assert client.get(BASE + "/benchmarks", headers=root).json()["available"] is False
    assert client.get(BASE + "/benchmarks/diagnose?name=t/broken.json", headers=root).status_code == 404


# ─── index health (ingestion diagnostics) ──────────────────────────────────────────────────────────────────────────────────

def test_quality_view_runs_ingestion_checks_confined_to_the_tenant(env):
    client, meta, _ = env
    meta.create_document(Document(id="bad_a", collection_id="coll_tenant_a", filename="x.pdf", status=DocumentStatus.FAILED,
                                  error="parser exploded on page 12", tenant_id="tenant_a"))
    meta.create_document(Document(id="bad_b", collection_id="coll_tenant_b", filename="y.pdf", status=DocumentStatus.FAILED,
                                  error="other tenant failure", tenant_id="tenant_b"))
    body = client.get(BASE + "/quality", headers=make_user(client, "a@example.com", "admin", "tenant_a")).json()
    checks = {c["id"]: c for c in body["index_health"]["checks"]}
    assert checks["ingestion_failures"]["status"] == "fail" and checks["ingestion_failures"]["count"] == 1
    assert checks["ingestion_failures"]["sample_document_ids"] == ["bad_a"]
    assert checks["ready_without_chunks"]["count"] == 1            # doc_tenant_a is ready but was never given chunks
    assert checks["vector_node_drift"]["status"] == "n/a"
    assert "no gold labels" in body["live"]["basis"]
