"""Live end-to-end check of sign-in / sign-out against the REAL app.

Starts the application on a spare port with a THROWAWAY database (your real data is never
touched), then drives it the way the browser does: cookie jar, CSRF header, Origin.

    python scripts/check_auth_flow.py

Takes about 90 seconds (it waits for a 1-minute access token to expire so the silent
refresh is exercised for real). Prints PASS/FAIL per check and exits non-zero on any failure.
"""
import os, subprocess, sys, tempfile, time, shutil
import httpx
from pathlib import Path

BACKEND = str(Path(__file__).resolve().parents[1])
PORT = 8021
BASE = f"http://127.0.0.1:{PORT}"
ORIGIN = "http://localhost:5173"
tmp = tempfile.mkdtemp(prefix="e2e_auth_")
PW = "Tr1cky-Horse-Battery-9x"
ADMIN_PW = "Another-Solid-Pass-77!"

env = {
    **os.environ,
    "TELEMETRY_DB_URL": f"sqlite:///{tmp}/app.db", "METADATA_DB_PATH": f"{tmp}/meta.db",
    "CHROMA_PERSIST_DIR": f"{tmp}/chroma", "UPLOAD_DIR": f"{tmp}/uploads", "ASSETS_DIR": f"{tmp}/assets",
    "JWT_SECRET": "e2e-secret-" + "x7Qp2LmN9vB4kR8sT1wZ", "AUTH_ENABLED": "true", "REGISTRATION_ENABLED": "true",
    "APP_ENV": "development", "ANALYTICS_ADMIN_TOKEN": "", "JWT_EXPIRE_MINUTES": "1",
    "RATE_LIMIT_ENABLED": "false", "PROVISION_ADMIN_PASSWORD": ADMIN_PW,
}
results = []

def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"   [{detail}]" if detail and not cond else ""))

def browser():
    """A client that behaves like the SPA: cookie jar + CSRF header on unsafe requests + Origin."""
    c = httpx.Client(base_url=BASE, timeout=30, headers={"Origin": ORIGIN})
    orig = c.request
    def request(method, url, **kw):
        headers = dict(kw.pop("headers", {}) or {})
        if method.upper() in ("POST", "PUT", "PATCH", "DELETE") and "X-CSRF-Token" not in headers:
            tok = c.cookies.get("rag_csrf")
            if tok: headers["X-CSRF-Token"] = tok
        return orig(method, url, headers=headers, **kw)
    c.request = request
    return c

subprocess.run([sys.executable, "scripts/provision_admin.py", "--email", "boss@e2e.test"], cwd=BACKEND, env=env,
               capture_output=True, text=True)
server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT)], cwd=BACKEND, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
try:
    for _ in range(60):
        try:
            if httpx.get(f"{BASE}/healthz", timeout=2).status_code == 200: break
        except Exception: time.sleep(1)
    else:
        raise SystemExit("server did not start")

    # 1. Anonymous
    a = browser()
    check("anonymous /me is 401", a.get("/api/auth/me").status_code == 401)
    check("anonymous /collections is 401", a.get("/api/collections").status_code == 401)

    # 2. Register + cookie flags
    r = a.post("/api/auth/register", json={"email": "alice@e2e.test", "password": PW, "display_name": "Alice"})
    check("register succeeds", r.status_code == 201, r.text[:150])
    body = r.json()
    check("no token in the response body", "access_token" not in body and "refresh_token" not in body)
    cookies = {h.split("=")[0]: h for h in r.headers.get_list("set-cookie")}
    check("session cookie is HttpOnly", "httponly" in cookies.get("rag_session", "").lower())
    check("refresh cookie is HttpOnly and scoped to /api/auth", "httponly" in cookies.get("rag_refresh", "").lower() and "path=/api/auth" in cookies.get("rag_refresh", "").lower())
    check("csrf cookie is readable by the page (not HttpOnly)", "rag_csrf" in cookies and "httponly" not in cookies["rag_csrf"].lower())
    check("cookies carry SameSite", all("samesite" in v.lower() for v in cookies.values()))
    check("new user is a plain user, not an admin", body["user"]["role"] == "user" and body["user"]["is_admin"] is False)

    # 3. Signed in
    check("/me works with the cookie", a.get("/api/auth/me").json()["email"] == "alice@e2e.test")
    check("protected endpoint works", a.get("/api/collections").status_code == 200)

    # 4. CSRF
    no_csrf = a.request("POST", "/api/collections", json={"name": "c1"}, headers={"X-CSRF-Token": "wrong"})
    check("write with a wrong CSRF token is refused", no_csrf.status_code in (401, 403), str(no_csrf.status_code))
    ok = a.post("/api/collections", json={"name": "c1"})
    check("write with the right CSRF token works", ok.status_code == 200, ok.text[:120])
    foreign = httpx.Client(base_url=BASE, headers={"Origin": "http://evil.example"}, cookies=a.cookies)
    evil = foreign.post("/api/collections", json={"name": "evil"}, headers={"X-CSRF-Token": a.cookies.get("rag_csrf")})
    check("write from a foreign Origin is refused even with the token", evil.status_code in (401, 403), str(evil.status_code))

    # 5. Wrong credentials: generic, no user enumeration
    b = browser()
    w1 = b.post("/api/auth/login", json={"email": "alice@e2e.test", "password": "wrong-password-1"})
    w2 = b.post("/api/auth/login", json={"email": "nobody@e2e.test", "password": "wrong-password-1"})
    check("wrong password is 401", w1.status_code == 401)
    check("unknown email gives the SAME answer (no account enumeration)", w2.status_code == 401 and w1.json() == w2.json(), f"{w1.json()} vs {w2.json()}")
    check("failed login sets no session cookies", "rag_session" not in b.cookies)

    # 6. Logout really ends the session (server side, not just cookies)
    saved = dict(a.cookies)
    lo = a.post("/api/auth/logout")
    check("logout returns 204", lo.status_code == 204, str(lo.status_code))
    check("/me after logout is 401", a.get("/api/auth/me").status_code == 401)
    replay = httpx.Client(base_url=BASE, headers={"Origin": ORIGIN}, cookies=saved)
    check("REPLAYING the old session cookie after logout is refused (revoked on the server)", replay.get("/api/auth/me").status_code == 401)
    check("the old refresh cookie cannot mint a new session", replay.post("/api/auth/refresh", headers={"X-CSRF-Token": saved.get("rag_csrf", "")}).status_code == 401)

    # 7. Log back in, as the SPA would
    li = a.post("/api/auth/login", json={"email": "alice@e2e.test", "password": PW})
    check("login again works", li.status_code == 200 and a.get("/api/auth/me").status_code == 200)

    # 8. Silent refresh once the 1-minute access cookie has expired
    print("... waiting 65s for the access cookie to expire")
    time.sleep(65)
    stale = httpx.Client(base_url=BASE, headers={"Origin": ORIGIN}, cookies={k: v for k, v in a.cookies.items() if k != "rag_session"})
    check("with the access cookie expired, a call is 401", stale.get("/api/auth/me").status_code == 401)
    rf = a.post("/api/auth/refresh")
    check("refresh issues a new session", rf.status_code == 200, rf.text[:120])
    check("and the call works again", a.get("/api/auth/me").status_code == 200)

    # 9. Sign out everywhere
    t1, t2 = browser(), browser()
    t1.post("/api/auth/login", json={"email": "alice@e2e.test", "password": PW})
    t2.post("/api/auth/login", json={"email": "alice@e2e.test", "password": PW})
    check("two devices signed in", t1.get("/api/auth/me").status_code == 200 and t2.get("/api/auth/me").status_code == 200)
    check("logout-all returns 204", t1.post("/api/auth/logout-all").status_code == 204)
    check("the OTHER device is signed out too", t2.get("/api/auth/me").status_code == 401)

    # 10. Password change signs out the other devices but keeps this one
    p1, p2 = browser(), browser()
    p1.post("/api/auth/login", json={"email": "alice@e2e.test", "password": PW})
    p2.post("/api/auth/login", json={"email": "alice@e2e.test", "password": PW})
    NEW = "Brand-New-Passphrase-42"
    pc = p1.post("/api/auth/password", json={"current_password": PW, "new_password": NEW})
    check("password change works", pc.status_code == 204, pc.text[:120])
    check("this device stays signed in", p1.get("/api/auth/me").status_code == 200)
    check("the other device is signed out", p2.get("/api/auth/me").status_code == 401)
    check("old password no longer works", browser().post("/api/auth/login", json={"email": "alice@e2e.test", "password": PW}).status_code == 401)
    check("new password works", browser().post("/api/auth/login", json={"email": "alice@e2e.test", "password": NEW}).status_code == 200)

    # 11. Admin vs user
    boss = browser()
    bl = boss.post("/api/auth/login", json={"email": "boss@e2e.test", "password": ADMIN_PW})
    check("admin signs in", bl.status_code == 200 and bl.json()["user"]["is_admin"] is True, bl.text[:150])
    check("admin can open the console API", boss.get("/api/admin/capabilities").status_code == 200)
    check("a regular user cannot", p1.get("/api/admin/capabilities").status_code == 403)
    check("anonymous cannot", httpx.get(f"{BASE}/api/admin/capabilities").status_code == 401)

    # 12. Deactivating an account kills its live session at once
    victim = browser()
    victim.post("/api/auth/register", json={"email": "victim@e2e.test", "password": PW})
    vid = victim.get("/api/auth/me").json()["user_id"]
    check("victim is signed in", victim.get("/api/collections").status_code == 200)
    dd = boss.patch(f"/api/auth/admin/users/{vid}", json={"is_active": False})
    check("admin deactivates the account", dd.status_code == 200, dd.text[:120])
    check("the deactivated user's EXISTING session stops working immediately", victim.get("/api/auth/me").status_code == 401)
    check("and they cannot sign in again", browser().post("/api/auth/login", json={"email": "victim@e2e.test", "password": PW}).status_code in (401, 403))

    # 13. Lockout after repeated failures, and it does not lock out other accounts
    k = browser()
    codes = [k.post("/api/auth/login", json={"email": "carol@e2e.test", "password": f"bad-pass-{i}"}).status_code for i in range(12)]
    check("repeated failures are throttled (429)", 429 in codes, str(codes))
    check("throttle carries a Retry-After", any(
        k.post("/api/auth/login", json={"email": "carol@e2e.test", "password": "bad"}).headers.get("retry-after") for _ in range(1)))
    check("other accounts are unaffected", browser().post("/api/auth/login", json={"email": "alice@e2e.test", "password": NEW}).status_code == 200)

    # 14. Audit trail records sign-ins and sign-outs
    ev = boss.get("/api/audit?limit=200").json()["events"]
    actions = {e["action"] for e in ev}
    check("audit log recorded login, logout and the deactivation", {"auth.login", "auth.logout", "user.update"} <= actions, str(sorted(actions)))
    secret_leak = any(PW in str(e) or NEW in str(e) or ADMIN_PW in str(e) for e in ev)
    check("no password appears anywhere in the audit log", not secret_leak)
finally:
    server.terminate()
    try: server.wait(timeout=10)
    except Exception: server.kill()
    shutil.rmtree(tmp, ignore_errors=True)

failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
if failed:
    print("FAILED:", failed)
    sys.exit(1)
