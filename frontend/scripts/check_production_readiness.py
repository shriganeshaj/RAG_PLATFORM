"""Live production-readiness checks against REAL servers (not TestClient).

Starts the application as separate OS processes on spare ports, each with a THROWAWAY
database (your data is never touched), and drives it over HTTP the way a browser or API
client would. What it proves, end to end:

  A. authentication + role matrix  - anonymous / viewer / user / manager / admin / super_admin
                                     against every class of endpoint
  B. tenant isolation              - a second tenant, and a private knowledge base inside one
  C. owner access to traces        - the asker reads their own verdict, redacted; others cannot
  D. oversized bodies              - refused BEFORE they are read (Content-Length and chunked)
  E. per-user quotas across workers- two processes sharing Redis admit exactly the limit
                                     (and, without Redis, N processes admit N times it)
  F. restart recovery              - a document being ingested when the process is KILLED does
                                     not stay `processing` forever
  G. production mode               - refuses an insecure configuration; /docs is off; secrets
                                     and stack traces do not appear in responses

    python scripts/check_production_readiness.py                 # A-D, F, G
    python scripts/check_production_readiness.py --redis-url redis://127.0.0.1:6380/14   # + E, and F with Redis
    python scripts/check_production_readiness.py --skip-live-llm  # no chat/ingestion that calls the model endpoints

Uses the real LLM/embedding endpoints from backend/.env for the one chat and the uploads,
unless --skip-live-llm. Exits non-zero on any failure.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parents[1]
PW = "Tr1cky-Horse-Battery-9x"
ROOT_PW = "Another-Solid-Pass-77!"
SECRET = "prodcheck-" + secrets.token_urlsafe(40)
results: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name + (f"   [{detail}]" if detail and not ok else ""), flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """One uvicorn process with its own data directory (or a shared one)."""

    def __init__(self, work: Path, name: str, env_extra: dict[str, str] | None = None, share: "Server | None" = None):
        self.name = name
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.dir = share.dir if share else work / name
        self.dir.mkdir(parents=True, exist_ok=True)
        d = str(self.dir).replace("\\", "/")
        self.env = {
            **os.environ,
            "TELEMETRY_DB_URL": f"sqlite:///{d}/app.db", "METADATA_DB_PATH": f"{d}/meta.db",
            "CHROMA_DB_DIR": f"{d}/chroma", "CHROMA_PERSIST_DIR": f"{d}/chroma", "UPLOAD_DIR": f"{d}/uploads",
            "ASSETS_DIR": f"{d}/assets", "TRACE_LOG_PATH": f"{d}/traces.jsonl", "SUMMARY_CACHE_PATH": f"{d}/summary.db",
            "JWT_SECRET": SECRET, "AUTH_ENABLED": "true", "REGISTRATION_ENABLED": "false",
            "APP_ENV": "development", "ANALYTICS_ADMIN_TOKEN": "", "RATE_LIMIT_ENABLED": "false",
            "PROVISION_ADMIN_PASSWORD": ROOT_PW, "CORS_ORIGINS": "http://localhost:5173",
            "ENTITY_EXTRACTION_ENABLED": "false", "FOLLOWUP_SUGGESTIONS_ENABLED": "false",
            "CACHE_ENABLED": "false", "REDIS_URL": "", **(env_extra or {}),
        }
        self.proc: subprocess.Popen | None = None

    def provision_admin(self, email: str) -> None:
        r = subprocess.run([sys.executable, "scripts/provision_admin.py", "--email", email],
                           cwd=BACKEND, env=self.env, capture_output=True, text=True)
        if r.returncode != 0:
            raise SystemExit(f"provision_admin failed: {r.stdout} {r.stderr}")

    def start(self) -> "Server":
        self.log = open(self.dir / f"{self.name}.log", "ab")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(self.port), "--log-level", "warning"],
            cwd=BACKEND, env=self.env, stdout=self.log, stderr=subprocess.STDOUT,
        )
        for _ in range(120):
            try:
                if httpx.get(f"{self.base}/healthz", timeout=2).status_code == 200:
                    return self
            except Exception:  # noqa: BLE001
                time.sleep(1)
            if self.proc.poll() is not None:
                break
        raise SystemExit(f"server {self.name} did not start; see {self.dir / (self.name + '.log')}")

    def kill(self) -> None:
        """A hard kill, like a crash or an OOM-kill: no shutdown hooks run."""
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=15)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except Exception:  # noqa: BLE001
                self.proc.kill()
        try:
            self.log.close()
        except Exception:  # noqa: BLE001
            pass


def api(base: str, token: str | None = None, origin: str | None = None) -> httpx.Client:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if origin:
        headers["Origin"] = origin
    return httpx.Client(base_url=base, headers=headers, timeout=60)


def login(base: str, email: str, password: str) -> str:
    r = httpx.post(f"{base}/api/auth/login", json={"email": email, "password": password},
                   headers={"X-Token-Delivery": "body"}, timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]


def make_account(root: httpx.Client, email: str, role: str, tenant: str | None = None) -> str:
    body = {"email": email, "password": PW, "role": role, "display_name": email.split("@")[0]}
    if tenant:
        body["tenant_id"] = tenant
    r = root.post("/api/auth/admin/users", json=body)
    assert r.status_code == 201, f"create {email}: {r.status_code} {r.text}"
    return r.json().get("user_id") or r.json().get("id")


def wait_ready(c: httpx.Client, collection_id: str, doc_id: str, seconds: int = 240) -> str:
    end = time.time() + seconds
    status = "?"
    while time.time() < end:
        docs = c.get("/api/documents", params={"collection_id": collection_id}).json()
        status = next((d["status"] for d in docs if d["id"] == doc_id), "?")
        if status in ("ready", "failed"):
            return status
        time.sleep(2)
    return status


DOC_TEXT = (
    "Kestrel Refund Policy.\n\nCustomers may request a full refund within 14 days of purchase. "
    "Refunds are issued to the original payment method within 5 business days of approval. "
    "Enterprise contracts are excluded from the 14-day window and follow the terms of their agreement.\n"
)


# ─── A-C: roles, tenancy, owner access ────────────────────────────────────────

def part_roles_and_tenancy(work: Path, live_llm: bool) -> None:
    print("\n== A. authentication and roles / B. tenant isolation / C. trace access (live) ==", flush=True)
    srv = Server(work, "roles")
    srv.provision_admin("root@pr.test")
    srv.start()
    try:
        base = srv.base
        anon = api(base)
        check("anonymous: /healthz and /readyz are open", anon.get("/healthz").status_code == 200 and anon.get("/readyz").status_code == 200)
        h = anon.get("/api/health")
        check("anonymous: /api/health is a bare status", h.status_code == 200 and set(h.json()) == {"status"}, h.text[:120])
        for path in ("/api/collections", "/api/auth/me", "/api/traces", "/api/progress", "/api/admin/capabilities",
                     "/api/analytics/overview", "/api/audit", "/api/mcp/thresholds", "/api/metrics/summary", "/api/entities"):
            code = anon.get(path).status_code
            check(f"anonymous: GET {path} is refused", code in (401, 403), str(code))
        check("anonymous: POST /api/chat is refused", anon.post("/api/chat", json={"query": "q", "collection_id": "x"}).status_code == 401)
        check("anonymous: POST /api/upload is refused", anon.post("/api/upload?collection_id=x", files={"file": ("a.txt", b"x")}).status_code == 401)

        root = api(base, login(base, "root@pr.test", ROOT_PW))
        accounts = {}
        for role in ("admin", "manager", "user", "viewer"):
            make_account(root, f"{role}_a@pr.test", role)
        make_account(root, "user2_a@pr.test", "user")
        make_account(root, "admin_b@pr.test", "admin", tenant="tenant_b")
        make_account(root, "user_b@pr.test", "user", tenant="tenant_b")
        for email in ("admin_a", "manager_a", "user_a", "viewer_a", "user2_a", "admin_b", "user_b"):
            accounts[email] = api(base, login(base, f"{email}@pr.test", PW))

        # role matrix: (method, path, body, {client: allowed statuses}). Everyone not listed must be refused.
        ok_all = lambda *names: {n: (200,) for n in names}  # noqa: E731
        matrix = [
            ("GET", "/api/auth/me", None, {**ok_all("viewer_a", "user_a", "manager_a", "admin_a", "root")}),
            ("GET", "/api/collections", None, {**ok_all("viewer_a", "user_a", "manager_a", "admin_a", "root")}),
            ("GET", "/api/traces", None, {**ok_all("manager_a", "admin_a", "root"), "viewer_a": (403,), "user_a": (403,)}),
            ("GET", "/api/metrics/summary", None, {**ok_all("manager_a", "admin_a", "root"), "viewer_a": (403,), "user_a": (403,)}),
            ("GET", "/api/admin/capabilities", None, {**ok_all("admin_a", "root"), "manager_a": (403,), "user_a": (403,), "viewer_a": (403,)}),
            ("GET", "/api/audit", None, {**ok_all("admin_a", "root"), "manager_a": (403,), "user_a": (403,), "viewer_a": (403,)}),
            ("GET", "/api/auth/admin/users", None, {**ok_all("admin_a", "root"), "manager_a": (403,), "user_a": (403,), "viewer_a": (403,)}),
            ("GET", "/api/analytics/overview", None, {**ok_all("root"), "admin_a": (403,), "manager_a": (403,), "user_a": (403,), "viewer_a": (403,)}),
            ("GET", "/api/admin/config", None, {**ok_all("root"), "admin_a": (403,), "manager_a": (403,), "user_a": (403,)}),
            ("PUT", "/api/mcp/thresholds", {"context_precision_min": 0.0, "faithfulness_min": 0.5},
             {**ok_all("root"), "admin_a": (403,), "manager_a": (403,), "user_a": (403,), "viewer_a": (403,)}),
            ("POST", "/api/collections", {"name": "from-role"}, {**ok_all("user_a", "manager_a", "admin_a", "root"), "viewer_a": (403,)}),
        ]
        accounts["root"] = root
        for method, path, body, expect in matrix:
            for who, allowed in expect.items():
                r = accounts[who].request(method, path, json=body)
                check(f"{who:10} {method:4} {path} -> {allowed}", r.status_code in allowed, f"{r.status_code} {r.text[:100]}")

        health_mgr = accounts["manager_a"].get("/api/health").json()
        health_root = root.get("/api/health").json()
        check("/api/health: a tenant manager gets a bare status", set(health_mgr) == {"status"}, str(list(health_mgr)))
        check("/api/health: a super_admin gets the platform detail", "versions" in health_root and "security" in health_root)

        # B. tenancy ------------------------------------------------------------------
        ua = accounts["user_a"]
        ca = ua.post("/api/collections", json={"name": "alice-private"}).json()["id"]
        up = ua.post(f"/api/upload?collection_id={ca}", files={"file": ("refunds.txt", DOC_TEXT.encode(), "text/plain")})
        check("user_a: uploads a document to their own collection", up.status_code == 200, up.text[:150])
        doc_a = up.json()["id"]
        status = wait_ready(ua, ca, doc_a) if live_llm else "skipped"
        if live_llm:
            check("the uploaded document is ingested and ready (real embedding endpoint, TLS verification ON)", status == "ready", status)

        ub = accounts["user_b"]
        foreign = [
            ("GET", f"/api/collections/{ca}", None), ("GET", f"/api/documents?collection_id={ca}", None),
            ("GET", f"/api/documents/{doc_a}", None), ("GET", f"/api/documents/{doc_a}/nodes", None),
            ("DELETE", f"/api/documents/{doc_a}", None), ("DELETE", f"/api/collections/{ca}", None),
            ("POST", "/api/chat", {"query": "refunds?", "collection_id": ca}),
            ("POST", "/api/chat/stream", {"query": "refunds?", "collection_id": ca}),
            ("POST", "/api/summarize", {"collection_id": ca}),
            ("GET", f"/api/entities?collection_id={ca}", None),
            ("GET", f"/api/collections/{ca}/grants", None),
            ("PATCH", f"/api/collections/{ca}/visibility", {"visibility": "tenant"}),
            ("GET", f"/api/progress/{doc_a}", None),
            ("POST", "/api/evaluate/compare", {"collection_id": ca, "query": "x"}),
        ]
        for method, path, body in foreign:
            r = ub.request(method, path, json=body)
            check(f"tenant_b user cannot reach tenant A's data: {method} {path.split('?')[0].replace(ca, '<A>').replace(doc_a, '<doc>')}",
                  r.status_code in (403, 404, 405, 422), f"{r.status_code} {r.text[:80]}")
        r = ub.post(f"/api/upload?collection_id={ca}", files={"file": ("x.txt", b"hello", "text/plain")})
        check("tenant_b user cannot upload into tenant A's collection", r.status_code in (403, 404), str(r.status_code))
        names_b = {c["name"] for c in ub.get("/api/collections").json()}
        check("tenant_b's collection list does not contain tenant A's", "alice-private" not in names_b, str(names_b))
        check("tenant_b admin cannot list tenant A's users", all(
            "@pr.test" not in u.get("email", "") or u.get("email", "").endswith("_b@pr.test")
            for u in accounts["admin_b"].get("/api/auth/admin/users").json().get("users", accounts["admin_b"].get("/api/auth/admin/users").json())
            if isinstance(u, dict)), "")
        r = accounts["admin_b"].get(f"/api/documents?collection_id={ca}")
        check("tenant_b ADMIN cannot read tenant A's documents either", r.status_code in (403, 404), str(r.status_code))

        # private knowledge base inside one tenant ------------------------------------
        for who in ("user2_a", "manager_a", "viewer_a"):
            r = accounts[who].get(f"/api/documents?collection_id={ca}")
            check(f"{who}: cannot list documents of user_a's PRIVATE collection", r.status_code in (403, 404), str(r.status_code))
        r = accounts["admin_a"].get(f"/api/documents?collection_id={ca}")
        check("admin_a (tenant admin): can", r.status_code == 200, str(r.status_code))
        check("user_a: still can", ua.get(f"/api/documents?collection_id={ca}").status_code == 200)

        # document-level grants -------------------------------------------------------
        ma = accounts["manager_a"]
        shared = ua.post("/api/collections", json={"name": "alice-shared", "visibility": "tenant"}).json()["id"]
        up2 = ua.post(f"/api/upload?collection_id={shared}", files={"file": ("secret.txt", b"The vault code is 4711, restricted to finance.", "text/plain")})
        sec_doc = up2.json()["id"]
        me_a = ua.get("/api/auth/me").json()["user_id"]
        g = ua.post(f"/api/collections/{shared}/documents/{sec_doc}/grants", json={"principal_type": "user", "principal_id": me_a, "permission": "document:read"})
        check("owner restricts a document to themselves", g.status_code == 201, g.text[:100])
        mgr_id = ma.get("/api/auth/me").json()["user_id"]
        check("manager cannot read the restricted document", ma.get(f"/api/documents/{sec_doc}").status_code == 404)
        check("manager cannot LIST its grants", ma.get(f"/api/collections/{shared}/documents/{sec_doc}/grants").status_code == 404)
        r = ma.post(f"/api/collections/{shared}/documents/{sec_doc}/grants", json={"principal_type": "user", "principal_id": mgr_id, "permission": "document:read"})
        check("manager cannot grant THEMSELVES access to it", r.status_code == 404, f"{r.status_code} {r.text[:80]}")
        check("...and still cannot read it afterwards", ma.get(f"/api/documents/{sec_doc}").status_code == 404)
        check("manager cannot delete it", ma.delete(f"/api/documents/{sec_doc}").status_code == 404)

        # C. owner access to traces -----------------------------------------------------
        if live_llm and status == "ready":
            chat = ua.post("/api/chat", json={"query": "How many days do customers have to request a refund?",
                                              "collection_id": ca, "mode": "async"}, timeout=180)
            check("user_a: asks a question (real LLM)", chat.status_code == 200, chat.text[:150])
            if chat.status_code == 200:
                tid = chat.json()["trace_id"]
                verdict = None
                end = time.time() + 150
                while time.time() < end:
                    t = ua.get(f"/api/traces/{tid}")
                    if t.status_code == 200 and t.json().get("metrics"):
                        verdict = t.json()
                        break
                    time.sleep(2)
                check("user_a (plain 'user' role) can read the verdict of their OWN answer", verdict is not None)
                if verdict:
                    check("...with the answer and the quality-gate decision", bool(verdict.get("answer")) and verdict.get("mcp_decision") is not None)
                    check("...but without the prompt / retrieved passages", "Kestrel Refund" not in json.dumps(verdict.get("spans", {})), "")
                check("a different plain user cannot read that trace", accounts["user2_a"].get(f"/api/traces/{tid}").status_code == 404)
                check("tenant_b cannot read that trace", ub.get(f"/api/traces/{tid}").status_code == 404)
                mt = ma.get(f"/api/traces/{tid}")
                check("a MANAGER cannot read a trace of someone's PRIVATE knowledge base (it holds the questions and passages)",
                      mt.status_code in (403, 404), str(mt.status_code))
                at = accounts["admin_a"].get(f"/api/traces/{tid}")
                check("the tenant ADMIN can read it, with the spans (operational access)",
                      at.status_code == 200 and "prompt" in json.dumps(at.json().get("spans", {})), str(at.status_code))
                check("a plain user still cannot LIST traces", ua.get("/api/traces").status_code == 403)
    finally:
        srv.stop()


# ─── D. bodies ────────────────────────────────────────────────────────────────

def part_bodies(work: Path) -> None:
    print("\n== D. oversized request bodies ==", flush=True)
    srv = Server(work, "bodies", {"MAX_UPLOAD_MB": "5", "MAX_BULK_TOTAL_MB": "8", "MAX_JSON_BODY_MB": "1"})
    srv.provision_admin("root@pr.test")
    srv.start()
    try:
        host, port = "127.0.0.1", srv.port
        # 1. declared Content-Length over the limit, ANONYMOUS: 413 and the body never sent
        c = http.client.HTTPConnection(host, port, timeout=20)
        c.putrequest("POST", "/api/upload?collection_id=x")
        c.putheader("Content-Type", "multipart/form-data; boundary=zz")
        c.putheader("Content-Length", str(50 * 1024 * 1024 * 1024))   # 50 GB
        c.endheaders()
        t0 = time.time()
        resp = c.getresponse()
        check("declared 50 GB anonymous upload: 413 immediately (not 401, nothing read)", resp.status == 413 and time.time() - t0 < 5, f"{resp.status} {time.time() - t0:.1f}s")
        resp.read()
        c.close()
        # 2. chunked body with no Content-Length, streamed past the limit, ANONYMOUS
        c = http.client.HTTPConnection(host, port, timeout=60)
        c.putrequest("POST", "/api/upload?collection_id=x")
        c.putheader("Content-Type", "multipart/form-data; boundary=zz")
        c.putheader("Transfer-Encoding", "chunked")
        c.endheaders()
        sent, status = 0, None
        try:
            # A well-formed multipart prefix, then file bytes without end: the parser has no reason
            # to answer 400, so only the size limit can stop this.
            head = (b'--zz\r\nContent-Disposition: form-data; name="file"; filename="a.txt"\r\n'
                    b'Content-Type: text/plain\r\n\r\n')
            c.send(f"{len(head):x}\r\n".encode() + head + b"\r\n")
            chunk = b"x" * (1024 * 1024)
            for _ in range(40):
                c.send(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                sent += len(chunk)
            c.send(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        try:
            status = c.getresponse().status
        except Exception:  # noqa: BLE001
            status = None
        check("chunked 40 MB anonymous upload (limit 5): refused 413, cut off mid-stream", status == 413, f"status={status} sent={sent // (1024 * 1024)}MB")
        c.close()
        # 3. oversized JSON
        try:
            r = httpx.post(f"{srv.base}/api/auth/login", content=b"{" + b" " * (2 * 1024 * 1024) + b"}",
                           headers={"Content-Type": "application/json"}, timeout=30)
            check("2 MB JSON body (limit 1 MB): 413", r.status_code == 413, str(r.status_code))
        except httpx.TransportError as exc:
            check("2 MB JSON body (limit 1 MB): 413", False, f"connection dropped before the answer was readable: {exc}")
        # 4. a normal request still works
        root = api(srv.base, login(srv.base, "root@pr.test", ROOT_PW))
        make_account(root, "u@pr.test", "user")
        u = api(srv.base, login(srv.base, "u@pr.test", PW))
        cid = u.post("/api/collections", json={"name": "c"}).json()["id"]
        small = u.post(f"/api/upload?collection_id={cid}", files={"file": ("a.txt", b"hello world " * 50, "text/plain")})
        check("a normal small upload is not blocked", small.status_code == 200, small.text[:100])
        big = u.post(f"/api/upload?collection_id={cid}", files={"file": ("b.txt", b"x" * (6 * 1024 * 1024), "text/plain")})
        check("a 6 MB file (limit 5 MB) is refused 413", big.status_code == 413, str(big.status_code))
        big2 = u.post(f"/api/upload?collection_id={cid}", files={"file": ("b2.txt", b"x" * (5 * 1024 * 1024 - 1024), "text/plain")})
        check("a file just UNDER the limit is accepted", big2.status_code == 200, str(big2.status_code))
        wrong = u.post(f"/api/upload?collection_id={cid}", files={"file": ("evil.exe", b"MZ", "application/octet-stream")})
        check("a disallowed file type is refused 415", wrong.status_code == 415, str(wrong.status_code))
        docs_before = len(u.get("/api/documents", params={"collection_id": cid}).json())
        bulk = u.post(f"/api/upload/bulk?collection_id={cid}", files=[("files", (f"f{i}.txt", b"y" * (3 * 1024 * 1024), "text/plain")) for i in range(4)])
        check("bulk of 4x3 MB (12 MB, bulk limit 8 MB): 413 and nothing saved", bulk.status_code == 413 and len(u.get("/api/documents", params={"collection_id": cid}).json()) == docs_before, f"{bulk.status_code}")
    finally:
        srv.stop()


# ─── E. quotas across workers ────────────────────────────────────────────────

def part_quotas(work: Path, redis_url: str | None) -> None:
    print("\n== E. per-user quotas across two worker processes ==", flush=True)
    limit = 5

    def run(label: str, redis: str) -> list[int]:
        prefix = f"prodcheck{uuid.uuid4().hex[:6]}:"
        extra = {"QUOTA_UPLOAD_PER_HOUR": str(limit), "REDIS_URL": redis, "REDIS_KEY_PREFIX": prefix}
        a = Server(work, f"{label}_a", extra)
        a.provision_admin("root@pr.test")
        a.start()
        b = Server(work, f"{label}_b", extra, share=a).start()
        try:
            root = api(a.base, login(a.base, "root@pr.test", ROOT_PW))
            make_account(root, "q@pr.test", "user")
            tok_a, tok_b = login(a.base, "q@pr.test", PW), login(b.base, "q@pr.test", PW)
            # A real collection of the user's own: the quota is charged after authorization, so a
            # made-up id would answer 404 and never reach the counter.
            qc = api(a.base, tok_a).post("/api/collections", json={"name": "quota"}).json()["id"]
            codes = []
            for i in range(2 * limit):
                base, tok = (a.base, tok_a) if i % 2 == 0 else (b.base, tok_b)
                # An invalid extension: the quota is charged BEFORE the type check, so this is a
                # cheap probe of the counter (415 = admitted, 429 = over quota).
                r = httpx.post(f"{base}/api/upload?collection_id={qc}", headers={"Authorization": f"Bearer {tok}"},
                               files={"file": ("x.exe", b"MZ")}, timeout=30)
                codes.append(r.status_code)
            return codes
        finally:
            b.stop()
            a.stop()

    local = run("local", "")
    check(f"WITHOUT Redis, two workers admit {2 * limit} (twice the limit): the old behaviour, now documented as single-worker only",
          sum(1 for c in local if c != 429) == 2 * limit, str(local))
    if not redis_url:
        print("SKIP shared-limit check (no --redis-url)")
        return
    shared = run("shared", redis_url)
    admitted = sum(1 for c in shared if c != 429)
    check(f"WITH Redis, two workers together admit exactly the limit ({limit})", admitted == limit, str(shared))
    check("...and the rest get 429", all(c == 429 for c in shared[limit:]), str(shared))


# ─── F. restart recovery ─────────────────────────────────────────────────────

def part_recovery(work: Path, redis_url: str | None, live_llm: bool) -> None:
    print("\n== F. a hard kill mid-ingestion does not leave the document 'processing' forever ==", flush=True)
    if not live_llm:
        print("SKIP (needs the real embedding endpoint)")
        return
    corpus = BACKEND / "benchmarks" / "quality" / "corpus"
    pdfs = sorted(corpus.glob("*.pdf")) if corpus.exists() else []
    if not pdfs:
        print("SKIP (no corpus PDFs found)")
        return
    extra = {"REDIS_URL": redis_url or "", "REDIS_KEY_PREFIX": f"prodcheck{uuid.uuid4().hex[:6]}:",
             "MAX_CONCURRENT_INGESTIONS": "1"}
    srv = Server(work, "recovery", extra)
    srv.provision_admin("root@pr.test")
    srv.start()
    try:
        root = api(srv.base, login(srv.base, "root@pr.test", ROOT_PW))
        make_account(root, "r@pr.test", "user")
        u = api(srv.base, login(srv.base, "r@pr.test", PW))
        cid = u.post("/api/collections", json={"name": "c"}).json()["id"]
        # A long text document: ingestion embeds it chunk by chunk, so it is still running when we kill the process.
        body = ("Section on policy %d. " + "The quick brown fox jumps over the lazy dog. " * 40 + "\n\n") * 1
        text = "".join((body % i) for i in range(1500))
        up = u.post(f"/api/upload?collection_id={cid}", files={"file": ("long.txt", text.encode(), "text/plain")})
        check("recovery: upload accepted", up.status_code == 200, up.text[:100])
        doc = up.json()["id"]
        time.sleep(6)
        before = next(d["status"] for d in u.get("/api/documents", params={"collection_id": cid}).json() if d["id"] == doc)
        check("recovery: the document is mid-ingestion when the process is killed", before == "processing", before)
        srv.kill()
        srv2 = Server(work, "recovery", extra, share=srv)
        srv2.start()
        try:
            u2 = api(srv2.base, login(srv2.base, "r@pr.test", PW))
            # Without Redis the startup sweep decides at once; with Redis the dead process's
            # heartbeat may still look alive for up to its 20 s TTL, so the early re-sweep
            # (30 s after startup) adopts the job.
            after = {}
            for _ in range(30):
                after = next(d for d in u2.get("/api/documents", params={"collection_id": cid}).json() if d["id"] == doc)
                if after["status"] != "processing":
                    break
                time.sleep(3)
            check(f"recovery: after the restart the document is 'failed' with a reason, not stuck 'processing'"
                  f"{' (with Redis still holding the old running job record)' if redis_url else ''}",
                  after["status"] == "failed" and "interrupted" in (after.get("error") or "").lower(),
                  f"{after['status']} / {after.get('error')}")
        finally:
            srv2.stop()
    finally:
        srv.stop()


# ─── G. production mode ───────────────────────────────────────────────────────

def part_production(work: Path) -> None:
    print("\n== G. production mode ==", flush=True)
    bad = Server(work, "prod_bad", {"APP_ENV": "production", "JWT_SECRET": "short", "REGISTRATION_ENABLED": "true"})
    p = subprocess.run([sys.executable, "-c", "import app.main"], cwd=BACKEND, env=bad.env, capture_output=True, text=True)
    # The refusal happens at startup (the first startup hook), so boot it and expect an early exit.
    bad.proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(bad.port)],
                                cwd=BACKEND, env=bad.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        out, _ = bad.proc.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        bad.proc.kill()
        out = ""
    check("production + weak JWT secret + open registration: the server REFUSES TO START", bad.proc.returncode not in (0, None), f"rc={bad.proc.returncode}")
    check("...and says why", "Refusing to start in production" in out and "JWT_SECRET" in out, out[-200:])

    good_env = {
        "APP_ENV": "production", "JWT_SECRET": "Xk9-" + secrets.token_urlsafe(40), "RBAC_ENABLED": "true",
        "REGISTRATION_ENABLED": "false", "CORS_ORIGINS": "https://rag.example.org", "LLM_VERIFY_SSL": "true",
        "ANALYTICS_ADMIN_TOKEN": "",
    }
    srv = Server(work, "prod_good", good_env)
    srv.provision_admin("root@pr.test")
    srv.start()
    try:
        a = api(srv.base)
        for path in ("/docs", "/redoc", "/openapi.json"):
            check(f"production: {path} is not served", a.get(path).status_code == 404, str(a.get(path).status_code))
        r = a.get("/api/collections")
        check("production: anonymous is refused", r.status_code == 401)
        hdr = a.get("/healthz").headers
        check("production: security headers are present", hdr.get("x-content-type-options") == "nosniff" and hdr.get("x-frame-options") == "DENY"
              and "frame-ancestors" in hdr.get("content-security-policy", ""))
        h = a.get("/api/auth/login", headers={"X-Forwarded-Proto": "https"})
        check("production: HSTS is sent over HTTPS", "max-age" in (httpx.get(f"{srv.base}/healthz", headers={"X-Forwarded-Proto": "https"}).headers.get("strict-transport-security", "")))
        # error responses carry no stack trace, path or secret
        weird = a.post("/api/auth/login", content=b'{"email": 5', headers={"Content-Type": "application/json"})
        check("production: a malformed request does not leak a traceback or file paths", "Traceback" not in weird.text and "\\app\\" not in weird.text and "/app/" not in weird.text, weird.text[:100])
        mal = a.get("/api/auth/me", headers={"X-Admin-Token": "président".encode("latin-1")})
        check("a non-ASCII X-Admin-Token is a clean refusal, not a 500", mal.status_code in (401, 403), str(mal.status_code))
        root = api(srv.base, login(srv.base, "root@pr.test", ROOT_PW))
        cookie_login = httpx.post(f"{srv.base}/api/auth/login", json={"email": "root@pr.test", "password": ROOT_PW}, timeout=30)
        flags = " ".join(cookie_login.headers.get_list("set-cookie")).lower()
        check("production: session cookies are Secure + HttpOnly + SameSite", "secure" in flags and "httponly" in flags and "samesite" in flags)
        log_text = (srv.dir / "prod_good.log").read_text(errors="ignore") if (srv.dir / "prod_good.log").exists() else ""
        check("the server log contains neither the JWT secret nor the admin password", good_env["JWT_SECRET"] not in log_text and ROOT_PW not in log_text)
    finally:
        srv.stop()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--redis-url", default=None, help="a Redis to use for the cross-worker checks (database number is used as given)")
    ap.add_argument("--skip-live-llm", action="store_true", help="skip steps that call the real model endpoints")
    ap.add_argument("--keep", action="store_true", help="keep the work directory (server logs, databases) and print its path")
    ap.add_argument("--only", nargs="*", default=None, help="parts to run: roles bodies quotas recovery production")
    args = ap.parse_args()
    work = Path(tempfile.mkdtemp(prefix="prodcheck_"))
    wanted = set(args.only or ["roles", "bodies", "quotas", "recovery", "production"])
    try:
        if "roles" in wanted:
            part_roles_and_tenancy(work, not args.skip_live_llm)
        if "bodies" in wanted:
            part_bodies(work)
        if "quotas" in wanted:
            part_quotas(work, args.redis_url)
        if "recovery" in wanted:
            part_recovery(work, args.redis_url, not args.skip_live_llm)
        if "production" in wanted:
            part_production(work)
    finally:
        if args.keep:
            print(f"work directory kept: {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    if failed:
        print("FAILED:")
        for n in failed:
            print("  -", n)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
