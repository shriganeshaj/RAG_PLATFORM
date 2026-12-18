"""
Authorization of the operational / admin surface, end to end through the real
app: authentication is required, roles gate the endpoint, and one tenant can
never read or change another tenant's data.

Characterization tests for the endpoints that used to be open (MCP thresholds,
traces, metrics, progress) or that only checked "does the collection exist"
(entities, assets, nodes, summarize, evaluate) — plus tenant scoping of the
user-management API.
"""
import pytest
from fastapi.testclient import TestClient

from app.auth.models import User
from app.core.config import get_settings
from app.db import metadata_store as metadata_store_module
from app.db.metadata_store import MetadataStore
from app.db.sql import reset_for_tests, session_scope
from app.main import app
from app.models.schemas import (
    Collection, Document, DocumentStatus, ExecutionMode, Trace,
)
from app.services import progress as progress_module
from app.services.observability import observability_service as obs_module

PASSWORD = "correct-horse-battery-1"
SUPER = "root@example.com"


@pytest.fixture
def env(monkeypatch, tmp_path):
    reset_for_tests(f"sqlite:///{tmp_path / 'authz.db'}")
    settings = get_settings()
    monkeypatch.setattr(settings, "jwt_secret", "test-secret-dashboard-authz-0123456789", raising=False)
    monkeypatch.setattr(settings, "auth_enabled", True, raising=False)
    monkeypatch.setattr(settings, "analytics_admin_token", "", raising=False)

    store = MetadataStore(str(tmp_path / "meta.db"))
    monkeypatch.setattr(metadata_store_module, "_store", store)
    monkeypatch.setattr(obs_module, "_observability_service", None)
    monkeypatch.setattr(progress_module, "_tracker", progress_module.ProgressTracker(), raising=False)

    for tenant in ("tenant_a", "tenant_b"):
        store.create_collection(Collection(id=f"coll_{tenant}", name=tenant, tenant_id=tenant))
        store.create_document(Document(
            id=f"doc_{tenant}", collection_id=f"coll_{tenant}", filename=f"{tenant}.pdf",
            status=DocumentStatus.READY,
        ))
        store.upsert_trace(Trace(
            trace_id=f"trace_{tenant}", query=f"secret question of {tenant}",
            collection_id=f"coll_{tenant}", mode=ExecutionMode.SYNC,
        ))

    with TestClient(app) as client:
        yield client, store


def make_user(client, email, role="user", tenant="tenant_a"):
    """Register, then place the account in a tenant/role the way an operator
    would (registration itself can never choose either)."""
    response = client.post(
        "/api/auth/register", json={"email": email, "password": PASSWORD},
        headers={"X-Token-Delivery": "body"},
    )
    assert response.status_code == 201, response.text
    with session_scope() as db:
        user = db.query(User).filter(User.email == email).one()
        if email == SUPER:
            user.role, user.is_admin = "super_admin", True
        else:
            user.role = role
            user.is_admin = role in ("admin", "super_admin")
        user.tenant_id = tenant
        db.commit()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


# ─── Authentication required ────────────────────────────────────────────────

@pytest.mark.parametrize("method,path,body", [
    ("GET", "/api/collections", None),
    ("GET", "/api/traces", None),
    ("GET", "/api/traces/trace_tenant_a", None),
    ("GET", "/api/metrics/summary", None),
    ("GET", "/api/progress", None),
    ("GET", "/api/mcp/thresholds", None),
    ("GET", "/api/mcp/stats", None),
    ("PUT", "/api/mcp/thresholds", {"context_precision_min": 0.1, "faithfulness_min": 0.1}),
    ("GET", "/api/entities?collection_id=coll_tenant_a", None),
    ("GET", "/api/documents/doc_tenant_a/nodes", None),
    ("POST", "/api/summarize", {"collection_id": "coll_tenant_a"}),
])
def test_anonymous_callers_are_refused(env, method, path, body):
    client, _ = env
    assert client.request(method, path, json=body).status_code == 401


# ─── Platform configuration is super_admin only ─────────────────────────────

THRESHOLDS = {"context_precision_min": 0.3, "faithfulness_min": 0.4}


@pytest.mark.parametrize("role", ["viewer", "user", "manager", "admin"])
def test_only_super_admin_may_change_mcp_thresholds(env, role):
    client, _ = env
    headers = make_user(client, f"{role}@example.com", role)
    assert client.put("/api/mcp/thresholds", json=THRESHOLDS, headers=headers).status_code == 403


def test_super_admin_may_change_mcp_thresholds(env):
    client, _ = env
    headers = make_user(client, SUPER, "super_admin")
    response = client.put("/api/mcp/thresholds", json=THRESHOLDS, headers=headers)
    assert response.status_code == 200, response.text


def test_machine_token_cannot_change_mcp_thresholds(env, monkeypatch):
    client, _ = env
    monkeypatch.setattr(get_settings(), "analytics_admin_token", "machine-token", raising=False)
    response = client.put("/api/mcp/thresholds", json=THRESHOLDS, headers={"X-Admin-Token": "machine-token"})
    assert response.status_code == 401


# ─── Global analytics are platform-level, not tenant-admin-level ────────────

def test_tenant_admin_cannot_read_global_analytics(env):
    client, _ = env
    headers = make_user(client, "admin-a@example.com", "admin")
    assert client.get("/api/analytics/overview", headers=headers).status_code == 403
    assert client.get("/api/analytics/health", headers=headers).status_code == 403


def test_super_admin_can_read_global_analytics(env):
    client, _ = env
    headers = make_user(client, SUPER, "super_admin")
    assert client.get("/api/analytics/overview", headers=headers).status_code == 200


# ─── Operational data (traces, metrics) ─────────────────────────────────────

@pytest.mark.parametrize("role", ["viewer", "user"])
def test_plain_users_cannot_read_traces_or_metrics(env, role):
    client, _ = env
    headers = make_user(client, f"{role}@example.com", role)
    assert client.get("/api/traces", headers=headers).status_code == 403
    assert client.get("/api/metrics/summary", headers=headers).status_code == 403


def test_trace_list_is_scoped_to_the_callers_tenant(env):
    client, _ = env
    headers = make_user(client, "mgr-a@example.com", "manager", "tenant_a")
    ids = {t["trace_id"] for t in client.get("/api/traces", headers=headers).json()}
    assert ids == {"trace_tenant_a"}


def test_trace_detail_of_another_tenant_is_not_found(env):
    client, _ = env
    headers = make_user(client, "mgr-b@example.com", "manager", "tenant_b")
    assert client.get("/api/traces/trace_tenant_a", headers=headers).status_code == 404
    assert client.get("/api/traces/trace_tenant_b", headers=headers).status_code == 200


def test_trace_list_filtered_by_a_foreign_collection_is_not_found(env):
    client, _ = env
    headers = make_user(client, "mgr-b@example.com", "manager", "tenant_b")
    assert client.get("/api/traces?collection_id=coll_tenant_a", headers=headers).status_code == 404


def test_super_admin_sees_traces_of_every_tenant(env):
    client, _ = env
    headers = make_user(client, SUPER, "super_admin")
    ids = {t["trace_id"] for t in client.get("/api/traces", headers=headers).json()}
    assert ids == {"trace_tenant_a", "trace_tenant_b"}


# ─── Cross-tenant reads that used to check only "collection exists" ─────────

def test_entities_of_another_tenant_are_not_found(env):
    client, _ = env
    headers = make_user(client, "user-b@example.com", "user", "tenant_b")
    assert client.get("/api/entities?collection_id=coll_tenant_a", headers=headers).status_code == 404


def test_document_nodes_of_another_tenant_are_not_found(env):
    client, _ = env
    headers = make_user(client, "user-b@example.com", "user", "tenant_b")
    assert client.get("/api/documents/doc_tenant_a/nodes", headers=headers).status_code == 404


def test_summarize_in_another_tenant_is_not_found(env):
    client, _ = env
    headers = make_user(client, "user-b@example.com", "user", "tenant_b")
    response = client.post("/api/summarize", json={"collection_id": "coll_tenant_a"}, headers=headers)
    assert response.status_code == 404


def test_evaluate_compare_in_another_tenant_is_not_found(env):
    client, _ = env
    headers = make_user(client, "mgr-b@example.com", "manager", "tenant_b")
    response = client.post(
        "/api/evaluate/compare", json={"collection_id": "coll_tenant_a", "query": "q"}, headers=headers,
    )
    assert response.status_code == 404


# ─── Background jobs ────────────────────────────────────────────────────────

def test_progress_lists_only_the_callers_tenant_jobs(env):
    client, _ = env
    tracker = progress_module.get_progress_tracker()
    tracker.start("doc_tenant_a", "ingestion", "tenant_a.pdf", collection_id="coll_tenant_a")
    tracker.start("doc_tenant_b", "ingestion", "tenant_b.pdf", collection_id="coll_tenant_b")

    headers = make_user(client, "user-b@example.com", "user", "tenant_b")
    jobs = client.get("/api/progress", headers=headers).json()["jobs"]
    assert {j["job_id"] for j in jobs} == {"doc_tenant_b"}
    assert client.get("/api/progress/doc_tenant_a", headers=headers).status_code == 404


def test_cancelling_another_tenants_job_is_not_found(env):
    client, _ = env
    progress_module.get_progress_tracker().start(
        "doc_tenant_a", "ingestion", "tenant_a.pdf", collection_id="coll_tenant_a",
    )
    headers = make_user(client, "user-b@example.com", "user", "tenant_b")
    assert client.post("/api/progress/doc_tenant_a/cancel", headers=headers).status_code == 404


# ─── User management is tenant-scoped ───────────────────────────────────────

def _emails(response):
    return {u["email"] for u in response.json()["users"]}


def test_tenant_admin_lists_only_their_own_tenants_users(env):
    client, _ = env
    admin_a = make_user(client, "admin-a@example.com", "admin", "tenant_a")
    make_user(client, "user-a@example.com", "user", "tenant_a")
    make_user(client, "user-b@example.com", "user", "tenant_b")
    assert _emails(client.get("/api/auth/admin/users", headers=admin_a)) == {
        "admin-a@example.com", "user-a@example.com",
    }


def test_super_admin_lists_users_of_every_tenant(env):
    client, _ = env
    root = make_user(client, SUPER, "super_admin", "default")
    make_user(client, "user-a@example.com", "user", "tenant_a")
    make_user(client, "user-b@example.com", "user", "tenant_b")
    assert {"user-a@example.com", "user-b@example.com"} <= _emails(
        client.get("/api/auth/admin/users", headers=root)
    )


def test_tenant_admin_cannot_modify_a_user_in_another_tenant(env):
    client, _ = env
    admin_a = make_user(client, "admin-a@example.com", "admin", "tenant_a")
    make_user(client, "user-b@example.com", "user", "tenant_b")
    with session_scope() as db:
        victim = db.query(User).filter(User.email == "user-b@example.com").one().user_id
    for payload in ({"is_active": False}, {"role": "manager"}):
        response = client.patch(f"/api/auth/admin/users/{victim}", json=payload, headers=admin_a)
        assert response.status_code == 404


def test_user_list_total_filters_and_pagination(env):
    client, _ = env
    admin_a = make_user(client, "admin-a@example.com", "admin", "tenant_a")
    for i in range(4):
        make_user(client, f"member{i}@example.com", "user", "tenant_a")

    page = client.get("/api/auth/admin/users?limit=2&offset=0", headers=admin_a).json()
    assert page["total"] == 5 and len(page["users"]) == 2

    found = client.get("/api/auth/admin/users?q=member3", headers=admin_a).json()
    assert [u["email"] for u in found["users"]] == ["member3@example.com"]
    assert found["total"] == 1

    only_admins = client.get("/api/auth/admin/users?role=admin", headers=admin_a).json()
    assert [u["email"] for u in only_admins["users"]] == ["admin-a@example.com"]
