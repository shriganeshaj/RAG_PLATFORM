"""The audit trail: append-only, tamper-evident, content-free, tenant-scoped."""
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from app import audit
from app.audit import models as audit_models
from app.audit import service
from app.auth.authorization import Identity
from app.auth.rbac import Role
from app.db.sql import Base


@pytest.fixture
def db(monkeypatch):
    """An isolated in-memory database that the audit service writes to."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(service, "session_scope", lambda: factory())
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(audit_enabled=True, trusted_proxies=""),
    )
    yield factory
    engine.dispose()


def _req(ip="203.0.113.5", xff=""):
    headers = [(b"x-forwarded-for", xff.encode())] if xff else []
    return Request({"type": "http", "method": "POST", "path": "/", "headers": headers,
                    "client": (ip, 1), "query_string": b"", "server": ("s", 80), "scheme": "http"})


def _alice():
    return Identity(user_id="u_alice", tenant_id="t1", role=Role.ADMIN)


def test_an_event_records_who_what_where_and_the_outcome(db):
    assert audit.record(
        "collection.delete", actor=_alice(), request=_req(), target_type="collection",
        target_id="coll_1", detail={"name": "Q3 reports"},
    )
    (ev,) = audit.query_events()
    assert (ev["action"], ev["actor_id"], ev["actor_role"], ev["tenant_id"]) == (
        "collection.delete", "u_alice", "admin", "t1")
    assert (ev["target_type"], ev["target_id"], ev["outcome"], ev["ip"]) == (
        "collection", "coll_1", "success", "203.0.113.5")
    assert ev["detail"] == {"name": "Q3 reports"}


def test_anonymous_and_denied_actions_are_recorded_too(db):
    audit.record("auth.login", actor=None, request=_req(), outcome="failure",
                 target_id=audit.identifier_digest("Someone@Example.com"))
    (ev,) = audit.query_events()
    assert ev["actor_type"] == "anonymous" and ev["outcome"] == "failure"
    assert ev["target_id"].startswith("h:") and "someone" not in json.dumps(ev).lower()


def test_content_never_enters_the_log(db):
    question = "What is our confidential Q3 acquisition target?"
    audit.record("chat.query", actor=_alice(), detail=audit.query_digest(question))
    dumped = json.dumps(audit.query_events())
    assert "acquisition" not in dumped and "confidential" not in dumped
    (ev,) = audit.query_events()
    assert ev["detail"]["query_len"] == len(question) and len(ev["detail"]["query_sha"]) == 16
    assert audit.query_digest(question) == audit.query_digest(question)      # stable: can be correlated


def test_the_client_ip_ignores_a_forged_forwarding_header(db):
    audit.record("document.upload", actor=_alice(), request=_req(ip="198.51.100.2", xff="6.6.6.6"))
    assert audit.query_events()[0]["ip"] == "198.51.100.2"


def test_an_untouched_chain_verifies(db):
    for i in range(5):
        audit.record("document.upload", actor=_alice(), target_id=f"doc_{i}")
    result = audit.verify_chain()
    assert result == {"ok": True, "checked": 5, "first_break": None, "pruned_before": False}


def test_editing_an_old_row_is_detected(db):
    for i in range(4):
        audit.record("document.delete", actor=_alice(), target_id=f"doc_{i}")
    with db() as s:                                    # someone with DB access rewrites history
        s.execute(text("UPDATE audit_events SET actor_id = 'u_someone_else' WHERE id = 2"))
        s.commit()
    result = audit.verify_chain()
    assert result["ok"] is False and result["first_break"]["id"] == 2
    assert "edited" in result["first_break"]["reason"]


def test_deleting_a_row_is_detected(db):
    for i in range(4):
        audit.record("grant.revoke", actor=_alice(), target_id=f"g_{i}")
    with db() as s:
        s.execute(text("DELETE FROM audit_events WHERE id = 2"))
        s.commit()
    result = audit.verify_chain()
    assert result["ok"] is False and result["first_break"]["id"] == 3
    assert "removed" in result["first_break"]["reason"]


def test_filters_and_tenant_scope(db):
    audit.record("auth.login", actor=_alice(), outcome="success")
    audit.record("auth.login", actor=None, outcome="failure")
    bob = Identity(user_id="u_bob", tenant_id="t2", role=Role.ADMIN)
    audit.record("document.delete", actor=bob)
    assert len(audit.query_events()) == 3
    assert [e["actor_id"] for e in audit.query_events(tenant_id="t2")] == ["u_bob"]
    assert len(audit.query_events(action="auth.*")) == 2
    assert len(audit.query_events(outcome="failure")) == 1
    assert len(audit.query_events(actor_id="u_alice")) == 1
    assert audit.query_events(limit=2)[0]["id"] > audit.query_events(limit=2)[1]["id"]      # newest first


def test_a_broken_audit_write_never_breaks_the_request_but_is_loud(db, monkeypatch, caplog):
    def boom():
        raise RuntimeError("database is down")

    monkeypatch.setattr(service, "session_scope", boom)
    with caplog.at_level("ERROR"):
        assert audit.record("document.delete", actor=_alice()) is False        # no exception
    assert "AUDIT WRITE FAILED" in caplog.text and "document.delete" in caplog.text


def test_it_can_be_switched_off(db, monkeypatch):
    monkeypatch.setattr("app.core.config.get_settings", lambda: SimpleNamespace(audit_enabled=False))
    assert audit.record("document.delete", actor=_alice()) is False
    assert audit.query_events() == []


def test_oversized_detail_is_truncated_not_stored(db):
    audit.record("x", actor=_alice(), detail={"blob": "a" * 50_000})
    assert audit.query_events()[0]["detail"] == {"truncated": True}


def test_the_model_is_registered_for_table_creation():
    assert "audit_events" in Base.metadata.tables
    assert audit_models.AuditEvent.__tablename__ == "audit_events"


# -- the API -----------------------------------------------------------------------

def test_a_tenant_admin_sees_only_their_tenant_and_a_super_admin_sees_all():
    from app.api.audit import _tenant_filter

    tenant_admin = SimpleNamespace(role="admin", tenant_id="t1")
    super_admin = SimpleNamespace(role="super_admin", tenant_id="t1")
    assert _tenant_filter(tenant_admin) == "t1"
    assert _tenant_filter(super_admin) is None
    assert _tenant_filter(None) is None                       # the machine token spans tenants


# -- end to end: real actions through the API leave audit rows -----------------------

@pytest.fixture
def client(monkeypatch):
    """The real app over an in-memory database that every thread SHARES.

    The suite's default URL is "sqlite://", which SQLAlchemy serves with one
    private database per thread: the request handler would write to one and this
    test would read another. A StaticPool engine makes them the same database."""
    from fastapi.testclient import TestClient

    from app.db import sql
    from app.main import app

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(sql, "_engine", engine)
    monkeypatch.setattr(sql, "_SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))
    with TestClient(app) as c:
        yield c
    engine.dispose()


def test_the_audit_api_is_closed_to_anonymous_callers(client):
    assert client.get("/api/audit").status_code in (401, 403)
    assert client.get("/api/audit/verify").status_code in (401, 403)


def test_creating_and_deleting_a_collection_is_audited_with_the_callers_ip(client):
    name = "audit-e2e-collection"
    created = client.post("/api/collections", json={"name": name, "description": ""}).json()
    cid = created["id"]
    assert client.delete(f"/api/collections/{cid}").status_code == 204

    mine = [e for e in audit.query_events(limit=200) if e["target_id"] == cid]
    assert [e["action"] for e in reversed(mine)] == ["collection.create", "collection.delete"]
    assert all(e["outcome"] == "success" and e["ip"] for e in mine)
    assert name not in json.dumps(mine)                     # identifiers, not content


def test_uploading_and_deleting_a_document_is_audited(client):
    cid = client.post("/api/collections", json={"name": "audit-e2e-docs", "description": ""}).json()["id"]
    try:
        up = client.post(
            "/api/upload", params={"collection_id": cid},
            files={"file": ("audit_note.txt", b"hello audit trail " * 20, "text/plain")},
        )
        assert up.status_code == 200
        doc_id = up.json()["id"]
        assert client.delete(f"/api/documents/{doc_id}").status_code == 204
        actions = [e["action"] for e in audit.query_events(limit=200) if e["target_id"] == doc_id]
        assert sorted(actions) == ["document.delete", "document.upload"]
        upload_event = next(e for e in audit.query_events(limit=200)
                            if e["target_id"] == doc_id and e["action"] == "document.upload")
        assert upload_event["detail"]["bytes"] == len(b"hello audit trail " * 20)
    finally:
        client.delete(f"/api/collections/{cid}")


def test_a_rejected_upload_is_not_audited_as_an_upload(client):
    cid = client.post("/api/collections", json={"name": "audit-e2e-reject", "description": ""}).json()["id"]
    try:
        before = len(audit.query_events(action="document.upload", limit=500))
        r = client.post("/api/upload", params={"collection_id": cid},
                        files={"file": ("virus.exe", b"MZ", "application/octet-stream")})
        assert r.status_code == 415
        assert len(audit.query_events(action="document.upload", limit=500)) == before
    finally:
        client.delete(f"/api/collections/{cid}")


def test_the_chain_stays_valid_after_real_traffic(client):
    cid = client.post("/api/collections", json={"name": "audit-e2e-chain", "description": ""}).json()["id"]
    client.delete(f"/api/collections/{cid}")
    assert audit.verify_chain()["ok"] is True
