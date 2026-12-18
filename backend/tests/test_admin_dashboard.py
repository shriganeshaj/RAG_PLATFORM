"""
The admin dashboard API, end to end through the real app: who may reach it, what
each audience sees, that every figure is derived from stored data, and that the
destructive/mutating actions are permission-checked, tenant-checked and audited.
"""
import json
import time

import pytest
from fastapi.testclient import TestClient

from app import audit
from app.api import deps
from app.auth.models import User
from app.core.config import get_settings
from app.db import metadata_store as metadata_store_module
from app.db.metadata_store import MetadataStore
from app.db.sql import reset_for_tests, session_scope
from app.main import app
from app.models.schemas import (
    Collection, Document, DocumentStatus, EvaluationMetrics, ExecutionMode, Trace, TraceSpan,
)
from app.services import progress as progress_module
from app.services.observability import observability_service as obs_module

PASSWORD = "Tr1cky-Horse-Battery-9x"
SUPER = "root@example.com"
NOW = time.time()


def _trace(trace_id, collection_id, *, generation_s=None, faithfulness=None, blocked=None):
    spans = {}
    if generation_s is not None:
        spans["generation"] = TraceSpan(name="generation", start_ts=NOW, end_ts=NOW + generation_s)
        spans["retrieval"] = TraceSpan(name="retrieval", start_ts=NOW, end_ts=NOW + 0.1)
    metrics = None
    if faithfulness is not None:
        metrics = EvaluationMetrics(
            context_precision=0.8, context_recall=0.6, faithfulness=faithfulness, answer_relevance=0.9,
        )
    return Trace(
        trace_id=trace_id, query="q", collection_id=collection_id, mode=ExecutionMode.SYNC,
        created_at=NOW - 60, spans=spans, metrics=metrics, blocked=blocked,
    )


@pytest.fixture
def env(monkeypatch, tmp_path):
    reset_for_tests(f"sqlite:///{tmp_path / 'dash.db'}")
    settings = get_settings()
    monkeypatch.setattr(settings, "jwt_secret", "test-secret-admin-dashboard-0123456789", raising=False)
    monkeypatch.setattr(settings, "auth_enabled", True, raising=False)
    monkeypatch.setattr(settings, "auth_admin_emails", SUPER, raising=False)
    monkeypatch.setattr(settings, "analytics_admin_token", "", raising=False)
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"), raising=False)
    monkeypatch.setattr(settings, "benchmark_report_dir", str(tmp_path / "reports"), raising=False)

    store = MetadataStore(str(tmp_path / "meta.db"))
    monkeypatch.setattr(metadata_store_module, "_store", store)
    monkeypatch.setattr(obs_module, "_observability_service", None)
    monkeypatch.setattr(progress_module, "_tracker", progress_module.ProgressTracker(), raising=False)

    for tenant in ("tenant_a", "tenant_b"):
        store.create_collection(Collection(id=f"coll_{tenant}", name=tenant, tenant_id=tenant))
        store.create_document(Document(
            id=f"doc_{tenant}", collection_id=f"coll_{tenant}", filename=f"{tenant}.pdf",
            status=DocumentStatus.READY, tenant_id=tenant, pipeline_version="pv1",
        ))
    store.create_document(Document(
        id="doc_failed_a", collection_id="coll_tenant_a", filename="broken.pdf",
        status=DocumentStatus.FAILED, error="parser exploded", tenant_id="tenant_a",
    ))
    with TestClient(app) as client:
        yield client, store, tmp_path
    app.dependency_overrides.clear()


def make_user(client, email, role="user", tenant="tenant_a"):
    response = client.post(
        "/api/auth/register", json={"email": email, "password": PASSWORD}, headers={"X-Token-Delivery": "body"},
    )
    assert response.status_code == 201, response.text
    with session_scope() as db:
        user = db.query(User).filter(User.email == email).one()
        user.role = role
        user.is_admin = role in ("admin", "super_admin")
        user.tenant_id = tenant
        db.commit()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


ADMIN_GETS = [
    "/api/admin/capabilities", "/api/admin/overview", "/api/admin/observability",
    "/api/admin/documents", "/api/admin/evaluations", "/api/admin/config",
]


# ─── Access ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path", ADMIN_GETS)
def test_anonymous_callers_get_401(env, path):
    client, *_ = env
    assert client.get(path).status_code == 401


@pytest.mark.parametrize("role", ["viewer", "user", "manager"])
@pytest.mark.parametrize("path", ADMIN_GETS)
def test_non_admins_get_403(env, role, path):
    client, *_ = env
    headers = make_user(client, f"{role}@example.com", role)
    assert client.get(path, headers=headers).status_code == 403


@pytest.mark.parametrize("path", ["/api/admin/evaluations", "/api/admin/config"])
def test_platform_only_endpoints_refuse_a_tenant_admin(env, path):
    client, *_ = env
    headers = make_user(client, "admin-a@example.com", "admin")
    assert client.get(path, headers=headers).status_code == 403


def test_reindex_requires_admin_and_a_signed_in_caller(env):
    client, *_ = env
    assert client.post("/api/admin/documents/doc_tenant_a/reindex").status_code == 401
    headers = make_user(client, "mgr@example.com", "manager")
    assert client.post("/api/admin/documents/doc_tenant_a/reindex", headers=headers).status_code == 403


# ─── Capabilities ───────────────────────────────────────────────────────────

def test_tenant_admin_capabilities_are_narrow(env):
    client, *_ = env
    headers = make_user(client, "admin-a@example.com", "admin")
    body = client.get("/api/admin/capabilities", headers=headers).json()
    assert body["scope"] == "tenant" and body["tenant_id"] == "tenant_a"
    assert "admin" not in body["can"]["assign_roles"]
    assert body["can"]["view_config"] is False
    assert body["can"]["edit_mcp_thresholds"] is False
    assert body["can"]["create_users_in_other_tenants"] is False


def test_super_admin_capabilities_are_platform_wide(env):
    client, *_ = env
    headers = make_user(client, SUPER, "super_admin", "default")
    body = client.get("/api/admin/capabilities", headers=headers).json()
    assert body["scope"] == "platform"
    assert "admin" in body["can"]["assign_roles"] and "super_admin" not in body["can"]["assign_roles"]
    assert body["can"]["edit_mcp_thresholds"] is True and body["can"]["view_config"] is True


# ─── Overview ───────────────────────────────────────────────────────────────

def test_overview_is_confined_to_the_admins_tenant(env):
    client, *_ = env
    admin_a = make_user(client, "admin-a@example.com", "admin", "tenant_a")
    make_user(client, "user-a@example.com", "user", "tenant_a")
    make_user(client, "user-b@example.com", "user", "tenant_b")

    body = client.get("/api/admin/overview", headers=admin_a).json()
    assert body["scope"] == "tenant"
    assert body["users"]["total"] == 2
    assert body["documents"] == {
        **body["documents"], "total": 2, "indexed": 1, "failed": 1, "processing": 0, "failure_rate": 0.5,
    }
    assert body["platform"]["available"] is False


def test_platform_admin_sees_every_tenant_and_platform_telemetry(env):
    client, *_ = env
    root = make_user(client, SUPER, "super_admin", "default")
    make_user(client, "user-a@example.com", "user", "tenant_a")
    make_user(client, "user-b@example.com", "user", "tenant_b")

    body = client.get("/api/admin/overview", headers=root).json()
    assert body["scope"] == "platform"
    assert body["users"]["total"] == 3
    assert body["documents"]["total"] == 3
    assert body["platform"]["available"] is True


def test_latency_and_quality_are_computed_from_stored_traces(env):
    client, store, _ = env
    for i, seconds in enumerate((1.0, 2.0, 3.0), start=1):
        store.upsert_trace(_trace(f"t{i}", "coll_tenant_a", generation_s=seconds, faithfulness=0.9, blocked=False))
    store.upsert_trace(_trace("t4", "coll_tenant_a", generation_s=4.0, faithfulness=0.2, blocked=True))
    store.upsert_trace(_trace("foreign", "coll_tenant_b", generation_s=99.0, faithfulness=0.1, blocked=True))

    body = client.get("/api/admin/overview?days=7", headers=make_user(client, "a@example.com", "admin")).json()

    gen = body["latency"]["stages"]["generation"]
    assert gen["n"] == 4  # the other tenant's slow trace is not in the sample
    assert gen["p50"] == 2500.0 and gen["mean"] == 2500.0
    assert gen["p99"] == pytest.approx(3970.0)
    assert list(body["latency"]["stages"])[:2] == ["retrieval", "generation"]  # pipeline order

    quality = body["quality"]
    assert quality["available"] and quality["evaluated"] == 4
    assert quality["faithfulness"] == pytest.approx(0.725)
    assert quality["block_rate"] == 0.25
    assert quality["hallucination_rate"] == 0.25
    assert body["chat"]["requests"] == 4 and body["chat"]["blocked"] == 1
    assert sum(day["requests"] for day in body["chat"]["daily"]) == 4
    assert len(body["chat"]["daily"]) == 7


def test_overview_carries_the_evaluation_split_trend_and_sources_the_dashboard_draws(env):
    client, store, _ = env
    for i, faith in enumerate((0.95, 0.85, 0.65, 0.2), start=1):
        store.upsert_trace(_trace(f"q{i}", "coll_tenant_a", generation_s=1.0, faithfulness=faith, blocked=False))
    store.upsert_trace(_trace("foreign", "coll_tenant_b", generation_s=1.0, faithfulness=0.1, blocked=False))

    body = client.get("/api/admin/overview?days=7", headers=make_user(client, "a@example.com", "admin")).json()

    # high >= 0.8, low < the hallucination threshold, medium is what is left; they partition the answers.
    assert body["quality"]["faithfulness_buckets"] == {"high": 2, "medium": 1, "low": 1}
    today = body["chat"]["daily"][-1]
    assert today["requests"] == 4 and "ndcg" in today
    # Only the caller's own ready knowledge bases, with failed documents left out.
    assert [(s["name"], s["documents"]) for s in body["sources"]] == [("tenant_a", 1)]


def test_summarization_jobs_are_not_counted_as_chat(env):
    client, store, _ = env
    store.upsert_trace(_trace("chat1", "coll_tenant_a", generation_s=1.0, faithfulness=0.9, blocked=False))
    slow = _trace("sum1", "coll_tenant_a", generation_s=120.0)
    slow.query = "[summarize] report.pdf"
    store.upsert_trace(slow)

    body = client.get("/api/admin/overview", headers=make_user(client, "a@example.com", "admin")).json()

    assert body["chat"]["requests"] == 1 and body["chat"]["summaries"] == 1
    assert body["latency"]["stages"]["generation"]["n"] == 1
    assert body["latency"]["stages"]["generation"]["p99"] == 1000.0  # the 120 s batch job is not in it


def test_missing_data_is_reported_unavailable_not_zero(env):
    client, *_ = env
    body = client.get("/api/admin/overview", headers=make_user(client, "a@example.com", "admin")).json()
    assert body["latency"]["available"] is False and body["latency"]["stages"] == {}
    assert body["quality"]["available"] is False
    assert body["chat"]["requests"] == 0


def test_health_reports_components_without_leaking_internals(env):
    client, *_ = env
    body = client.get("/api/admin/overview", headers=make_user(client, "a@example.com", "admin")).json()
    health = body["health"]
    assert health["status"] in ("ok", "degraded")
    assert set(health["components"]) >= {"metadata_db", "vector_store", "auth_telemetry_db", "redis"}
    text = json.dumps(health)
    assert "meta.db" not in text and "sqlite" not in text.lower()


def test_observability_scopes_to_a_collection_and_refuses_foreign_ones(env):
    client, store, _ = env
    store.upsert_trace(_trace("t1", "coll_tenant_a", generation_s=1.0, faithfulness=0.9, blocked=False))
    headers = make_user(client, "a@example.com", "admin")
    ok = client.get("/api/admin/observability?collection_id=coll_tenant_a", headers=headers)
    assert ok.status_code == 200 and ok.json()["samples"] == 1
    assert ok.json()["grounding"]["available"] is False
    assert client.get("/api/admin/observability?collection_id=coll_tenant_b", headers=headers).status_code == 404


# ─── Documents ──────────────────────────────────────────────────────────────

def test_document_list_is_tenant_scoped_and_shows_errors(env):
    client, *_ = env
    headers = make_user(client, "admin-a@example.com", "admin")
    body = client.get("/api/admin/documents", headers=headers).json()
    assert {d["id"] for d in body["documents"]} == {"doc_tenant_a", "doc_failed_a"}
    failed = next(d for d in body["documents"] if d["id"] == "doc_failed_a")
    assert failed["error"] == "parser exploded" and failed["collection_name"] == "tenant_a"
    assert {c["id"] for c in body["collections"]} == {"coll_tenant_a"}


def test_document_list_filters_search_and_pagination(env):
    client, *_ = env
    headers = make_user(client, "admin-a@example.com", "admin")
    failed = client.get("/api/admin/documents?status=failed", headers=headers).json()
    assert [d["id"] for d in failed["documents"]] == ["doc_failed_a"] and failed["total"] == 1
    found = client.get("/api/admin/documents?q=BROKEN", headers=headers).json()
    assert [d["id"] for d in found["documents"]] == ["doc_failed_a"]
    page = client.get("/api/admin/documents?limit=1&offset=1", headers=headers).json()
    assert page["total"] == 2 and len(page["documents"]) == 1
    assert client.get("/api/admin/documents?status=bogus", headers=headers).status_code == 422


def test_document_list_refuses_a_foreign_collection(env):
    client, *_ = env
    headers = make_user(client, "admin-a@example.com", "admin")
    assert client.get("/api/admin/documents?collection_id=coll_tenant_b", headers=headers).status_code == 404


def test_platform_admin_lists_documents_of_every_tenant(env):
    client, *_ = env
    root = make_user(client, SUPER, "super_admin", "default")
    ids = {d["id"] for d in client.get("/api/admin/documents", headers=root).json()["documents"]}
    assert ids == {"doc_tenant_a", "doc_tenant_b", "doc_failed_a"}


# ─── Re-index / retry ───────────────────────────────────────────────────────

class _Fake:
    """Stands in for the vector store, asset store and ingestion service."""

    def __init__(self):
        self.calls = []

    def delete_document(self, document_id):
        self.calls.append(("delete", document_id))

    def ingest(self, *args):
        self.calls.append(("ingest", args))


@pytest.fixture
def reindex_env(env, monkeypatch):
    client, store, tmp_path = env
    fake = _Fake()
    submitted = []
    app.dependency_overrides[deps.get_vector_store_dep] = lambda: fake
    app.dependency_overrides[deps.get_asset_store_dep] = lambda: fake
    app.dependency_overrides[deps.get_ingestion_service] = lambda: fake
    monkeypatch.setattr("app.api.admin_dashboard.submit_ingestion", lambda fn, *a: submitted.append((fn, a)))
    return client, store, tmp_path, fake, submitted


def _stored_upload(tmp_path, document):
    from app.api.upload import upload_file_path

    path = upload_file_path(document.id, document.filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4 fake")


def test_reindex_without_the_original_upload_is_refused_and_changes_nothing(reindex_env):
    client, store, _, fake, submitted = reindex_env
    headers = make_user(client, "admin-a@example.com", "admin")
    response = client.post("/api/admin/documents/doc_failed_a/reindex", headers=headers)
    assert response.status_code == 409
    assert store.get_document("doc_failed_a").status == DocumentStatus.FAILED
    assert not fake.calls and not submitted


def test_reindex_retries_a_failed_document_and_is_audited(reindex_env):
    client, store, tmp_path, fake, submitted = reindex_env
    _stored_upload(tmp_path, store.get_document("doc_failed_a"))
    headers = make_user(client, "admin-a@example.com", "admin")

    response = client.post("/api/admin/documents/doc_failed_a/reindex", headers=headers)

    assert response.status_code == 202, response.text
    assert store.get_document("doc_failed_a").status == DocumentStatus.PROCESSING
    assert ("delete", "doc_failed_a") in fake.calls  # stale index cleared before the rebuild
    assert len(submitted) == 1
    events = audit.query_events(tenant_id="tenant_a", action="document.reindex", limit=10)
    assert [e["target_id"] for e in events] == ["doc_failed_a"]


def test_reindex_of_another_tenants_document_is_not_found(reindex_env):
    client, store, tmp_path, _, submitted = reindex_env
    _stored_upload(tmp_path, store.get_document("doc_tenant_b"))
    headers = make_user(client, "admin-a@example.com", "admin", "tenant_a")
    assert client.post("/api/admin/documents/doc_tenant_b/reindex", headers=headers).status_code == 404
    assert not submitted


def test_reindex_of_a_document_still_processing_is_a_conflict(reindex_env):
    client, store, tmp_path, _, submitted = reindex_env
    store.update_document_status("doc_tenant_a", DocumentStatus.PROCESSING)
    _stored_upload(tmp_path, store.get_document("doc_tenant_a"))
    headers = make_user(client, "admin-a@example.com", "admin")
    assert client.post("/api/admin/documents/doc_tenant_a/reindex", headers=headers).status_code == 409
    assert not submitted


def test_reindex_of_an_unknown_document_is_not_found(reindex_env):
    client, *_ = reindex_env
    headers = make_user(client, "admin-a@example.com", "admin")
    assert client.post("/api/admin/documents/nope/reindex", headers=headers).status_code == 404


# ─── Evaluation reports ─────────────────────────────────────────────────────

def _write_report(tmp_path, name="smoke.json", **extra):
    directory = tmp_path / "reports"
    directory.mkdir(exist_ok=True)
    (directory / name).write_text(json.dumps({
        "label": "smoke", "profile": "default", "finished_at": "2026-10-13 09:46:49Z", "k": 5,
        "n_errors": 0,
        "overall": {"n": 6, "answer_fact_recall": 1.0, "cand_mrr": 0.9, "judge_faithfulness": 0.93,
                    "citation_precision": 0.88, "some_other_metric": 7},
        "by_category": {"factual": {"n": 3}},
        "latency": {"generation_ms": {"p50": 1, "p95": 2}},
        "versions": {"prompt_version": "v2"},
        "server_env": {"JWT_SECRET": "must-never-be-served"},
        "rows": [{"question": "private question text"}],
        **extra,
    }), encoding="utf-8")


def test_evaluations_report_unavailable_when_none_exist(env):
    client, *_ = env
    root = make_user(client, SUPER, "super_admin", "default")
    body = client.get("/api/admin/evaluations", headers=root).json()
    assert body["available"] is False and body["reports"] == []


def test_evaluations_list_and_detail_omit_rows_and_environment(env):
    client, _, tmp_path = env
    _write_report(tmp_path)
    root = make_user(client, SUPER, "super_admin", "default")

    listing = client.get("/api/admin/evaluations", headers=root).json()
    assert listing["available"] and listing["reports"][0]["overall"]["judge_faithfulness"] == 0.93
    assert "some_other_metric" not in listing["reports"][0]["overall"]

    detail = client.get("/api/admin/evaluations/smoke.json", headers=root)
    assert detail.status_code == 200
    assert "must-never-be-served" not in detail.text and "private question" not in detail.text
    assert detail.json()["by_category"] == {"factual": {"n": 3}}


@pytest.mark.parametrize("name", ["..%2Fsecret.json", "..%5Csecret.json", "nope.json", "a.txt", ".hidden.json"])
def test_evaluation_detail_rejects_traversal_and_unknown_names(env, name):
    client, _, tmp_path = env
    _write_report(tmp_path)
    (tmp_path / "secret.json").write_text(json.dumps({"overall": {"n": 1}}), encoding="utf-8")
    root = make_user(client, SUPER, "super_admin", "default")
    assert client.get(f"/api/admin/evaluations/{name}", headers=root).status_code == 404


# ─── Configuration ──────────────────────────────────────────────────────────

def test_config_shows_only_allow_listed_settings_and_never_secret_values(env):
    client, *_ = env
    root = make_user(client, SUPER, "super_admin", "default")
    response = client.get("/api/admin/config", headers=root)
    assert response.status_code == 200
    text = response.text
    assert "test-secret-admin-dashboard" not in text
    body = response.json()
    secrets = {s["key"]: s["configured"] for s in body["secrets"]}
    assert secrets["jwt_secret"] is True
    assert all(isinstance(v, bool) for v in secrets.values())
    assert body["editable"] == ["mcp_thresholds"]


def test_mcp_thresholds_outside_the_score_range_are_rejected(env):
    client, *_ = env
    root = make_user(client, SUPER, "super_admin", "default")
    for bad in ({"context_precision_min": 1.5, "faithfulness_min": 0.5},
                {"context_precision_min": 0.5, "faithfulness_min": -0.1}):
        assert client.put("/api/mcp/thresholds", json=bad, headers=root).status_code == 422
    good = {"context_precision_min": 0.3, "faithfulness_min": 0.4}
    assert client.put("/api/mcp/thresholds", json=good, headers=root).status_code == 200


# ─── User management through the dashboard's endpoints ──────────────────────

def test_tenant_admin_cannot_create_admins_or_cross_tenant_accounts(env):
    client, *_ = env
    admin_a = make_user(client, "admin-a@example.com", "admin", "tenant_a")
    base = {"password": PASSWORD, "display_name": "x"}
    assert client.post("/api/auth/admin/users", json={**base, "email": "n1@example.com", "role": "admin"},
                       headers=admin_a).status_code == 403
    assert client.post("/api/auth/admin/users", json={**base, "email": "n2@example.com", "role": "super_admin"},
                       headers=admin_a).status_code == 403
    assert client.post("/api/auth/admin/users",
                       json={**base, "email": "n3@example.com", "role": "user", "tenant_id": "tenant_b"},
                       headers=admin_a).status_code == 403
    created = client.post("/api/auth/admin/users", json={**base, "email": "n4@example.com", "role": "manager"},
                          headers=admin_a)
    assert created.status_code == 201 and created.json()["tenant_id"] == "tenant_a"


def test_nobody_creates_a_super_admin_through_the_api(env):
    client, *_ = env
    root = make_user(client, SUPER, "super_admin", "default")
    response = client.post(
        "/api/auth/admin/users",
        json={"email": "x@example.com", "password": PASSWORD, "role": "super_admin"}, headers=root,
    )
    assert response.status_code == 403
