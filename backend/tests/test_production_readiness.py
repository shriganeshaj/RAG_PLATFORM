"""Regression tests for the production-readiness pass (API level).

Each test pins a defect that was reproduced against the code BEFORE it was fixed
(see docs/PRODUCTION_READINESS.md for the list). They go through the real app with
real accounts, not mocked authorization, because the property protected is the
combination of listing, direct access, ownership and document-level grants.
"""
import io
import json

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.auth.models import User
from app.core.config import get_settings
from app.db import metadata_store as metadata_store_module
from app.db.metadata_store import MetadataStore
from app.db.sql import reset_for_tests, session_scope
from app.main import app
from app.models.schemas import (
    Collection, Document, DocumentStatus, ExecutionMode, Trace, TraceSpan,
)
from app.services.observability import observability_service as obs_module

PASSWORD = "Tr1cky-Horse-Battery-9x"


class _Fake:
    def __getattr__(self, name):
        return lambda *a, **k: None


@pytest.fixture
def env(monkeypatch, tmp_path):
    reset_for_tests(f"sqlite:///{tmp_path / 'prod.db'}")
    settings = get_settings()
    monkeypatch.setattr(settings, "jwt_secret", "test-secret-production-readiness-0123456789", raising=False)
    monkeypatch.setattr(settings, "auth_enabled", True, raising=False)
    monkeypatch.setattr(settings, "analytics_admin_token", "", raising=False)
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"), raising=False)
    monkeypatch.setattr(settings, "trace_log_path", str(tmp_path / "traces.jsonl"), raising=False)
    store = MetadataStore(str(tmp_path / "meta.db"))
    monkeypatch.setattr(metadata_store_module, "_store", store)
    monkeypatch.setattr(obs_module, "_observability_service", None)
    fake = _Fake()
    app.dependency_overrides[deps.get_vector_store_dep] = lambda: fake
    app.dependency_overrides[deps.get_asset_store_dep] = lambda: fake
    with TestClient(app) as client:
        yield client, store
    app.dependency_overrides.clear()


def make_user(client, email, role="user", tenant="default"):
    response = client.post(
        "/api/auth/register", json={"email": email, "password": PASSWORD}, headers={"X-Token-Delivery": "body"},
    )
    assert response.status_code == 201, response.text
    with session_scope() as db:
        user = db.query(User).filter(User.email == email).one()
        user.role, user.is_admin, user.tenant_id = role, role in ("admin", "super_admin"), tenant
        db.commit()
        user_id = user.user_id
    return {"Authorization": f"Bearer {response.json()['access_token']}"}, user_id


def shared_collection(store, owner_id="", tenant="default", cid="coll_shared", visibility="tenant"):
    store.create_collection(Collection(
        id=cid, name=cid, tenant_id=tenant, visibility=visibility, owner_user_id=owner_id,
    ))
    return cid


def ready_document(store, doc_id, collection_id, name="a.pdf", **extra):
    store.create_document(Document(
        id=doc_id, collection_id=collection_id, filename=name, status=DocumentStatus.READY, **extra,
    ))


# ─── Document-level grants cannot be used to bypass the document ACL ─────────

@pytest.fixture
def restricted(env):
    """A shared knowledge base with one document restricted to a named user, and a
    manager who is NOT that user."""
    client, store = env
    manager, manager_id = make_user(client, "manager@example.com", "manager")
    _, insider_id = make_user(client, "insider@example.com", "user")
    cid = shared_collection(store)
    ready_document(store, "doc_open", cid, "open.pdf")
    ready_document(store, "doc_secret", cid, "secret.pdf")
    store.grant_document_access("doc_secret", cid, "user", insider_id, "document:read")
    return client, store, manager, manager_id, cid


def test_manager_without_a_grant_cannot_read_a_restricted_document(restricted):
    client, _, manager, _, _ = restricted
    assert client.get("/api/documents/doc_secret", headers=manager).status_code == 404


def test_manager_cannot_list_grants_of_a_restricted_document_they_lack(restricted):
    client, _, manager, _, cid = restricted
    r = client.get(f"/api/collections/{cid}/documents/doc_secret/grants", headers=manager)
    assert r.status_code == 404, r.text


def test_manager_cannot_grant_themselves_a_restricted_document(restricted):
    client, store, manager, manager_id, cid = restricted
    r = client.post(
        f"/api/collections/{cid}/documents/doc_secret/grants",
        json={"principal_type": "user", "principal_id": manager_id, "permission": "document:read"},
        headers=manager,
    )
    assert r.status_code == 404, r.text
    principals = {g.get("principal_id") for g in store.list_document_grants("doc_secret")}
    assert manager_id not in principals
    assert client.get("/api/documents/doc_secret", headers=manager).status_code == 404


def test_manager_cannot_revoke_the_restriction_on_a_document_they_lack(restricted):
    client, store, manager, _, cid = restricted
    grants = store.list_document_grants("doc_secret")
    assert grants
    principal = grants[0]
    r = client.delete(
        f"/api/collections/{cid}/documents/doc_secret/grants/{principal['principal_type']}/{principal['principal_id']}",
        headers=manager,
    )
    assert r.status_code == 404, r.text
    assert store.list_document_grants("doc_secret"), "the restriction must still be in place"


def test_grant_endpoints_still_work_for_a_manager_on_an_unrestricted_document(restricted):
    client, _, manager, _, cid = restricted
    r = client.get(f"/api/collections/{cid}/documents/doc_open/grants", headers=manager)
    assert r.status_code == 200, r.text


def test_grant_endpoints_work_for_someone_who_holds_the_restricted_document(restricted):
    client, store, _, _, cid = restricted
    insider, insider_id = make_user(client, "insider2@example.com", "manager")
    store.grant_document_access("doc_secret", cid, "user", insider_id, "document:read")
    r = client.get(f"/api/collections/{cid}/documents/doc_secret/grants", headers=insider)
    assert r.status_code == 200, r.text


# ─── A manager sees that a private knowledge base exists, not what is in it ───

def test_manager_cannot_list_the_documents_of_someone_elses_private_collection(env):
    client, store = env
    manager, _ = make_user(client, "manager@example.com", "manager")
    _, owner_id = make_user(client, "owner@example.com", "user")
    cid = shared_collection(store, owner_id=owner_id, cid="coll_private", visibility="private")
    ready_document(store, "doc_p", cid, "payroll.pdf")
    assert client.get(f"/api/documents?collection_id={cid}", headers=manager).status_code == 403
    assert client.get("/api/documents/doc_p", headers=manager).status_code == 403


def test_the_owner_still_lists_their_private_collection(env):
    client, store = env
    owner, owner_id = make_user(client, "owner@example.com", "user")
    cid = shared_collection(store, owner_id=owner_id, cid="coll_private", visibility="private")
    ready_document(store, "doc_p", cid, "payroll.pdf")
    r = client.get(f"/api/documents?collection_id={cid}", headers=owner)
    assert r.status_code == 200 and [d["id"] for d in r.json()] == ["doc_p"]


# ─── An identical upload cannot reveal a document the uploader may not read ───

def test_identical_upload_does_not_clone_from_or_reveal_a_hidden_document(env, monkeypatch):
    client, store = env
    settings = get_settings()
    monkeypatch.setattr(settings, "duplicate_detection_enabled", True, raising=False)
    # Ingestion itself is out of scope here: capture what would have been queued.
    queued = []
    monkeypatch.setattr("app.api.upload.submit_ingestion", lambda fn, *a: queued.append((fn.__name__, a)))
    _, owner_id = make_user(client, "owner@example.com", "user")
    spy, spy_id = make_user(client, "spy@example.com", "user")

    hidden = shared_collection(store, owner_id=owner_id, cid="coll_hidden", visibility="private")
    content = b"quarterly layoffs plan: confidential"
    import hashlib
    ready_document(
        store, "doc_hidden", hidden, "plan.txt",
        content_hash=hashlib.sha256(content).hexdigest(),
        pipeline_version=settings.ingestion_pipeline_version,
    )

    r = client.post("/api/collections", json={"name": "mine"}, headers=spy)
    mine = r.json()["id"]
    up = client.post(
        f"/api/upload?collection_id={mine}", headers=spy,
        files={"file": ("copy.txt", io.BytesIO(content), "text/plain")},
    )
    assert up.status_code == 200, up.text
    assert up.json().get("cloned_from") in (None, ""), "the hidden document's id must not be revealed"
    assert "doc_hidden" not in up.text
    assert queued and queued[0][0] == "ingest", "a fresh ingest, not a clone of a hidden document"


def test_identical_upload_still_clones_from_a_document_the_uploader_can_read(env, monkeypatch):
    client, store = env
    settings = get_settings()
    monkeypatch.setattr(settings, "duplicate_detection_enabled", True, raising=False)
    queued = []
    monkeypatch.setattr("app.api.upload.submit_ingestion", lambda fn, *a: queued.append((fn.__name__, a)))
    user, _ = make_user(client, "user@example.com", "user")
    shared = shared_collection(store, cid="coll_open")
    content = b"holiday calendar 2026"
    import hashlib
    ready_document(
        store, "doc_src", shared, "cal.txt", content_hash=hashlib.sha256(content).hexdigest(),
        pipeline_version=settings.ingestion_pipeline_version,
    )
    mine = client.post("/api/collections", json={"name": "mine"}, headers=user).json()["id"]
    up = client.post(
        f"/api/upload?collection_id={mine}", headers=user,
        files={"file": ("cal2.txt", io.BytesIO(content), "text/plain")},
    )
    assert up.status_code == 200, up.text
    assert up.json()["cloned_from"] == "doc_src"
    assert queued[0][0] == "clone_from"


# ─── Traces: owners read their own verdict; restricted text stays restricted ──

def _trace(store, trace_id, collection_id, user_id, document_id=None, answer="the answer", query="the question"):
    store.upsert_trace(Trace(
        trace_id=trace_id, query=query, collection_id=collection_id, document_id=document_id,
        mode=ExecutionMode.ASYNC, answer=answer, blocked=False, user_id=user_id,
        spans={"generation": TraceSpan(
            name="generation", start_ts=1.0, end_ts=2.0,
            data={"prompt": "SECRET PROMPT with passages", "answer": answer, "chunks": 3, "cached": True},
        )},
    ))


def test_a_plain_user_can_read_the_verdict_of_their_own_answer(env):
    client, store = env
    alice, alice_id = make_user(client, "alice@example.com", "user")
    cid = shared_collection(store)
    _trace(store, "trace_alice", cid, alice_id)
    r = client.get("/api/traces/trace_alice", headers=alice)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["answer"] == "the answer" and body["blocked"] is False
    assert "SECRET PROMPT" not in r.text, "the prompt carries the retrieved passages"
    assert body["spans"]["generation"]["data"] == {"chunks": 3, "cached": True}


def test_a_viewer_can_read_the_verdict_of_their_own_answer(env):
    client, store = env
    vera, vera_id = make_user(client, "vera@example.com", "viewer")
    cid = shared_collection(store)
    _trace(store, "trace_vera", cid, vera_id)
    assert client.get("/api/traces/trace_vera", headers=vera).status_code == 200


def test_a_plain_user_cannot_read_someone_elses_trace(env):
    client, store = env
    _, alice_id = make_user(client, "alice@example.com", "user")
    bob, _ = make_user(client, "bob@example.com", "user")
    cid = shared_collection(store)
    _trace(store, "trace_alice", cid, alice_id)
    assert client.get("/api/traces/trace_alice", headers=bob).status_code == 404


def test_a_plain_user_still_cannot_list_traces(env):
    client, _ = env
    alice, _ = make_user(client, "alice@example.com", "user")
    assert client.get("/api/traces", headers=alice).status_code == 403


def test_anonymous_cannot_read_a_trace(env):
    client, store = env
    cid = shared_collection(store)
    _trace(store, "trace_x", cid, "someone")
    assert client.get("/api/traces/trace_x").status_code == 401


def test_a_manager_without_a_grant_gets_a_restricted_traces_text_redacted(restricted):
    client, store, manager, _, cid = restricted
    _trace(store, "trace_secret", cid, "insider-id", document_id="doc_secret",
           answer="RESTRICTED-TEXT quoted from the document", query="what does secret.pdf say")
    one = client.get("/api/traces/trace_secret", headers=manager)
    assert one.status_code == 200
    listed = client.get("/api/traces", headers=manager).json()
    for payload in (one.text, str(listed)):
        assert "RESTRICTED-TEXT" not in payload
        assert "SECRET PROMPT" not in payload
        assert "what does secret.pdf say" not in payload
        assert "doc_secret" not in payload, "the restricted document's id must not leak either"


def test_a_manager_sees_everything_in_a_collection_without_restrictions(env):
    client, store = env
    manager, _ = make_user(client, "manager@example.com", "manager")
    cid = shared_collection(store)
    _trace(store, "trace_open", cid, "somebody-else")
    body = client.get("/api/traces/trace_open", headers=manager).json()
    assert body["answer"] == "the answer"
    assert "SECRET PROMPT" in str(body["spans"])


# ─── Deleting data deletes the copies of it that traces hold ──────────────────

def test_deleting_a_document_removes_traces_pinned_to_it(env, tmp_path):
    client, store = env
    admin, _ = make_user(client, "admin@example.com", "admin")
    cid = shared_collection(store)
    ready_document(store, "doc_gone", cid, "gone.pdf")
    _trace(store, "trace_pinned", cid, "u1", document_id="doc_gone", answer="TEXT OF GONE")
    _trace(store, "trace_other", cid, "u1", document_id=None, answer="unrelated")
    log = tmp_path / "traces.jsonl"
    log.write_text(
        json.dumps({"trace_id": "trace_pinned", "collection_id": cid, "document_id": "doc_gone", "answer": "TEXT OF GONE"})
        + "\n" + json.dumps({"trace_id": "trace_other", "collection_id": cid, "document_id": None}) + "\n",
        encoding="utf-8",
    )
    assert client.delete("/api/documents/doc_gone", headers=admin).status_code == 204
    assert store.get_trace("trace_pinned") is None
    assert store.get_trace("trace_other") is not None
    assert "TEXT OF GONE" not in log.read_text(encoding="utf-8")
    assert "trace_other" in log.read_text(encoding="utf-8")


def test_deleting_a_collection_removes_its_traces(env, tmp_path):
    client, store = env
    admin, _ = make_user(client, "admin@example.com", "admin")
    cid = shared_collection(store)
    keep = shared_collection(store, cid="coll_keep")
    _trace(store, "trace_a", cid, "u1")
    _trace(store, "trace_b", keep, "u1")
    log = tmp_path / "traces.jsonl"
    log.write_text(
        json.dumps({"trace_id": "trace_a", "collection_id": cid}) + "\n"
        + json.dumps({"trace_id": "trace_b", "collection_id": keep}) + "\n", encoding="utf-8",
    )
    assert client.delete(f"/api/collections/{cid}", headers=admin).status_code == 204
    assert store.get_trace("trace_a") is None and store.get_trace("trace_b") is not None
    assert "trace_a" not in log.read_text(encoding="utf-8")


# ─── /api/health: platform detail is for platform operators ───────────────────

def test_a_tenant_manager_gets_only_a_bare_health_status(env):
    client, _ = env
    manager, _ = make_user(client, "manager@example.com", "manager")
    assert client.get("/api/health", headers=manager).json().keys() == {"status"}


def test_a_super_admin_gets_the_health_detail(env):
    client, _ = env
    root, _ = make_user(client, "root@example.com", "super_admin")
    body = client.get("/api/health", headers=root).json()
    assert "versions" in body and "security" in body


def test_anonymous_health_is_a_bare_status(env):
    client, _ = env
    assert client.get("/api/health").json().keys() == {"status"}


# ─── Oversized request bodies are refused before they are read ───────────────

def test_an_oversized_upload_is_refused_before_authentication_or_parsing(env):
    client, _ = env
    limit = get_settings().max_upload_mb * 1024 * 1024
    r = client.post(
        "/api/upload?collection_id=x", content=b"x", headers={
            "Content-Length": str(limit + 5 * 1024 * 1024),
            "Content-Type": "multipart/form-data; boundary=zz",
        },
    )
    # Not 401: the size verdict comes first, so an anonymous caller cannot make the
    # server spool gigabytes before being asked who they are.
    assert r.status_code == 413, r.text


def test_an_oversized_json_body_is_refused(env):
    client, _ = env
    alice, _ = make_user(client, "alice@example.com", "user")
    big = "x" * (get_settings().max_json_body_mb * 1024 * 1024 + 10)
    r = client.post("/api/chat", content=big, headers={**alice, "Content-Type": "application/json"})
    assert r.status_code == 413


def test_a_chunked_body_with_no_content_length_is_cut_off_with_413_not_400(env):
    """Found by the live run: FastAPI turns any exception raised while it parses a body
    into a generic 400, so the mid-stream cut-off must be an HTTPException."""
    client, _ = env
    alice, _ = make_user(client, "alice@example.com", "user")
    limit = get_settings().max_json_body_mb * 1024 * 1024

    def body():
        chunk = b"x" * (256 * 1024)
        for _ in range(limit // len(chunk) + 8):
            yield chunk

    r = client.post("/api/chat", content=body(), headers={**alice, "Content-Type": "application/json"})
    assert r.status_code == 413, (r.status_code, r.text[:200])
    assert "MB limit" in r.text


def test_a_normal_upload_is_not_blocked_by_the_size_limit(env, monkeypatch):
    client, store = env
    monkeypatch.setattr("app.api.upload.submit_ingestion", lambda fn, *a: None)
    user, _ = make_user(client, "user@example.com", "user")
    mine = client.post("/api/collections", json={"name": "mine"}, headers=user).json()["id"]
    r = client.post(
        f"/api/upload?collection_id={mine}", headers=user,
        files={"file": ("a.txt", io.BytesIO(b"hello world" * 100), "text/plain")},
    )
    assert r.status_code == 200, r.text


def test_bulk_upload_refuses_when_any_file_is_over_the_cap_and_saves_none(env, monkeypatch):
    client, store = env
    monkeypatch.setattr(get_settings(), "max_upload_mb", 1, raising=False)
    queued = []
    monkeypatch.setattr("app.api.upload.submit_ingestion", lambda fn, *a: queued.append(a))
    user, _ = make_user(client, "user@example.com", "user")
    mine = client.post("/api/collections", json={"name": "mine"}, headers=user).json()["id"]
    r = client.post(
        f"/api/upload/bulk?collection_id={mine}", headers=user,
        files=[
            ("files", ("small.txt", io.BytesIO(b"fine"), "text/plain")),
            ("files", ("big.txt", io.BytesIO(b"x" * (1024 * 1024 + 10)), "text/plain")),
        ],
    )
    assert r.status_code == 413, r.text
    assert queued == [], "the small file must not have been ingested behind an error response"
    assert store.list_documents(mine) == []


# ─── Per-user quotas ──────────────────────────────────────────────────────────

def test_chat_is_limited_per_user_with_retry_after(env, monkeypatch):
    client, store = env
    from app.core import rate_limit

    rate_limit.reset_for_tests()
    monkeypatch.setattr(get_settings(), "quota_chat_per_minute", 3, raising=False)
    alice, _ = make_user(client, "alice@example.com", "user")
    bob, _ = make_user(client, "bob@example.com", "user")
    cid = shared_collection(store)
    body = {"query": "hello there", "collection_id": cid}
    codes = [client.post("/api/chat", json=body, headers=alice).status_code for _ in range(5)]
    assert 429 not in codes[:3], codes
    assert codes[3] == 429 and codes[4] == 429, codes
    limited = client.post("/api/chat", json=body, headers=alice)
    assert limited.headers.get("retry-after")
    # another user is unaffected by alice's use
    assert client.post("/api/chat", json=body, headers=bob).status_code != 429
    rate_limit.reset_for_tests()
