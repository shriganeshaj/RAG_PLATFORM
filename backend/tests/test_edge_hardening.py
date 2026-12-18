"""Edge hardening: upload limits, proxy-aware client IP, security headers, health
without leaks, restart recovery, and the fail-closed chat cancel."""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.core.hardening import (
    ALLOWED_UPLOAD_EXTENSIONS, SecurityHeadersMiddleware, check_upload_name, client_ip,
    read_upload_capped,
)
from app.models.schemas import DocumentStatus


# -- uploads ---------------------------------------------------------------------

def test_only_supported_file_types_are_accepted():
    for ok in ("report.pdf", "Notes.DOCX", "sheet.xlsx", "data.csv", "pic.JPG", "readme.md", "a.txt"):
        assert check_upload_name(ok) == ok
    for bad in ("malware.exe", "script.sh", "archive.zip", "noextension", "", None, "page.html"):
        with pytest.raises(HTTPException) as ei:
            check_upload_name(bad)
        assert ei.value.status_code == 415
    assert ".pdf" in ALLOWED_UPLOAD_EXTENSIONS


class _FakeUpload:
    """Serves `total` bytes in chunks and records how much was actually read."""
    def __init__(self, total: int):
        self.remaining, self.served = total, 0

    async def read(self, n: int = -1) -> bytes:
        take = min(self.remaining, n if n and n > 0 else self.remaining)
        self.remaining -= take
        self.served += take
        return b"x" * take


def test_an_upload_under_the_cap_is_read_completely():
    up = _FakeUpload(3 * 1024 * 1024)
    data = asyncio.run(read_upload_capped(up, max_bytes=5 * 1024 * 1024))
    assert len(data) == 3 * 1024 * 1024


def test_an_oversized_upload_is_refused_without_reading_it_all():
    up = _FakeUpload(500 * 1024 * 1024)                          # a "500 MB" body
    with pytest.raises(HTTPException) as ei:
        asyncio.run(read_upload_capped(up, max_bytes=5 * 1024 * 1024))
    assert ei.value.status_code == 413
    assert up.served <= 6 * 1024 * 1024                          # stopped right after the cap


# -- client IP behind a proxy ----------------------------------------------------

def _request(peer: str, xff: str = "") -> Request:
    headers = [(b"x-forwarded-for", xff.encode())] if xff else []
    return Request({"type": "http", "method": "GET", "path": "/", "headers": headers,
                    "client": (peer, 1234), "query_string": b"", "server": ("s", 80), "scheme": "http"})


def test_forwarded_for_is_ignored_unless_the_peer_is_a_trusted_proxy():
    # No trusted proxies: a caller must not be able to pick their own rate-limit bucket.
    assert client_ip(_request("203.0.113.7", xff="1.2.3.4"), "") == "203.0.113.7"
    # A peer that is not in the trusted list is just a client sending a header.
    assert client_ip(_request("203.0.113.7", xff="1.2.3.4"), "10.0.0.0/8") == "203.0.113.7"


def test_behind_a_trusted_proxy_the_real_client_is_found_and_forgery_is_ignored():
    trusted = "10.0.0.0/8"
    assert client_ip(_request("10.0.0.5", xff="198.51.100.9"), trusted) == "198.51.100.9"
    # The client forged "1.2.3.4"; the proxy appended the address it actually saw.
    assert client_ip(_request("10.0.0.5", xff="1.2.3.4, 198.51.100.9"), trusted) == "198.51.100.9"
    # Two proxies in a row are both skipped.
    assert client_ip(_request("10.0.0.5", xff="198.51.100.9, 10.0.0.4"), trusted) == "198.51.100.9"


# -- security headers ------------------------------------------------------------

def _headers_app(hsts: bool) -> TestClient:
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware, hsts=hsts)

    @app.get("/x")
    def x():
        return {"ok": True}

    @app.get("/docs-like")
    def d():
        return {"ok": True}

    return TestClient(app)


def test_security_headers_are_set_on_every_response():
    h = _headers_app(hsts=False).get("/x").headers
    assert h["x-content-type-options"] == "nosniff"
    assert h["x-frame-options"] == "DENY"
    assert h["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in h["content-security-policy"]
    assert "strict-transport-security" not in h


def test_hsts_is_sent_only_over_https_and_only_when_enabled():
    plain = _headers_app(hsts=True).get("/x")
    assert "strict-transport-security" not in plain.headers               # plain http: pointless
    behind_tls = _headers_app(hsts=True).get("/x", headers={"X-Forwarded-Proto": "https"})
    assert "max-age=31536000" in behind_tls.headers["strict-transport-security"]
    off = _headers_app(hsts=False).get("/x", headers={"X-Forwarded-Proto": "https"})
    assert "strict-transport-security" not in off.headers


# -- health ----------------------------------------------------------------------

@pytest.fixture
def api():
    from app.main import app
    with TestClient(app) as client:
        yield client


def test_liveness_never_depends_on_anything(api):
    r = api.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_a_failing_dependency_is_reported_without_leaking_its_error(api, monkeypatch):
    secret = "postgresql://admin:hunter2@10.9.8.7/prod"

    def boom():
        raise RuntimeError(f"cannot connect to {secret}")

    monkeypatch.setattr("app.db.metadata_store.get_metadata_store", boom)
    ready = api.get("/readyz")
    assert ready.status_code == 503 and ready.json() == {"status": "not_ready"}
    assert secret not in ready.text and "hunter2" not in ready.text
    health = api.get("/api/health")
    assert health.json()["status"] == "degraded"
    assert "hunter2" not in health.text and "10.9.8.7" not in health.text


# -- restart recovery ------------------------------------------------------------

def test_documents_left_processing_by_a_restart_are_failed_not_stuck_forever(monkeypatch):
    from app.services.ingestion import recovery

    updates = []
    docs = [SimpleNamespace(id="doc_orphan", filename="a.pdf"), SimpleNamespace(id="doc_elsewhere", filename="b.pdf")]
    store = SimpleNamespace(
        list_processing_documents=lambda: docs,
        update_document_status=lambda doc_id, status, **kw: updates.append((doc_id, status, kw.get("error"))),
    )
    # doc_elsewhere is demonstrably still running on another replica: a Redis job record
    # naming an owner that is still beating. (A bare "running" record is NOT enough: a
    # dead process leaves exactly that behind; see test_production_hardening.py.)
    from app.core import redis_client
    from app.services.progress import ProgressTracker
    monkeypatch.setattr(
        ProgressTracker, "_remote_job",
        staticmethod(lambda job_id: {"status": "running", "owner_instance": "replica-2"}
                     if job_id == "doc_elsewhere" else None),
    )
    monkeypatch.setattr(redis_client, "instance_alive", lambda instance_id: instance_id == "replica-2")
    assert recovery.recover_interrupted_ingestions(store) == 1
    assert [u[0] for u in updates] == ["doc_orphan"]
    assert updates[0][1] == DocumentStatus.FAILED and "restart" in updates[0][2]


# -- chat cancel -----------------------------------------------------------------

def test_cancelling_a_trace_whose_owner_cannot_be_established_is_refused(monkeypatch):
    from app.api import chat
    from app.services import cancellation

    requested = []
    monkeypatch.setattr(cancellation, "request_cancel", lambda t: requested.append(t))
    obs = SimpleNamespace(collection_of=lambda trace_id: None)      # finished / other replica / invented id
    with pytest.raises(HTTPException) as ei:
        chat.cancel_chat("trace_guessed_by_attacker", http_request=None, identity=SimpleNamespace(), observability=obs, store=None)
    assert ei.value.status_code == 404
    assert requested == []                                          # no stop flag was written
