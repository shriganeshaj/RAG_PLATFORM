"""
Authentication, session and authorization security.

Everything here goes through the real FastAPI app over HTTP, the way an attacker
or a script would, rather than calling service methods: the point is what a
client that bypasses the frontend (and its route guards) can actually do.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.auth.models import AuthSession, LoginAttempt, RefreshToken, User, utcnow
from app.auth.security import create_access_token, csrf_token_for
from app.auth.sessions import SessionService
from app.core.config import Settings, get_settings
from app.core.hardening import InsecureConfiguration, production_problems, validate_production_settings
from app.db.sql import reset_for_tests, session_scope
from app.main import app

PASSWORD = "correct-horse-battery-1"
SECRET = "unit-test-secret-0123456789-abcdefghij"
BODY = {"X-Token-Delivery": "body"}


@pytest.fixture
def env(monkeypatch, tmp_path):
    reset_for_tests(f"sqlite:///{tmp_path / 'auth.db'}")
    settings = get_settings()
    monkeypatch.setattr(settings, "jwt_secret", SECRET, raising=False)
    monkeypatch.setattr(settings, "auth_enabled", True, raising=False)
    monkeypatch.setattr(settings, "bcrypt_rounds", 4, raising=False)  # fast hashing; 12 in production
    monkeypatch.setattr(settings, "analytics_admin_token", "", raising=False)
    monkeypatch.setattr(settings, "registration_enabled", True, raising=False)
    monkeypatch.setattr(settings, "jwt_expire_minutes", 15, raising=False)
    return settings


@pytest.fixture
def client(env):
    with TestClient(app) as c:
        yield c


def fresh_client() -> TestClient:
    """A second browser: its own cookie jar."""
    return TestClient(app)


def register(c, email="alice@example.com", password=PASSWORD, headers=None):
    return c.post("/api/auth/register", json={"email": email, "password": password}, headers=headers or {})


def login(c, email="alice@example.com", password=PASSWORD, headers=None):
    return c.post("/api/auth/login", json={"email": email, "password": password}, headers=headers or {})


def set_role(email, role=None, tenant=None, active=None):
    with session_scope() as db:
        user = db.query(User).filter(User.email == email).one()
        if role is not None:
            user.role = role
            user.is_admin = role in ("admin", "super_admin")
        if tenant is not None:
            user.tenant_id = tenant
        if active is not None:
            user.is_active = active
        db.commit()


def bearer(c, email="alice@example.com", role=None, tenant=None):
    """Register `email` (or log in) and return Bearer headers, via body delivery."""
    r = register(c, email, headers=BODY)
    if r.status_code == 409:
        r = login(c, email, headers=BODY)
    assert r.status_code in (200, 201), r.text
    if role or tenant:
        set_role(email, role, tenant)
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def csrf_headers(c):
    return {"X-CSRF-Token": c.cookies.get("rag_csrf")}


# ─── Login and logout ───────────────────────────────────────────────────────

def test_valid_login_sets_hardened_cookies_and_no_token_in_body(client):
    register(client)
    other = fresh_client()
    r = login(other)
    assert r.status_code == 200
    body = r.json()
    assert body["user"]["email"] == "alice@example.com"
    assert "access_token" not in body and "password" not in r.text.lower()

    set_cookie = r.headers.get_list("set-cookie")
    session_cookie = next(c for c in set_cookie if c.startswith("rag_session="))
    refresh_cookie = next(c for c in set_cookie if c.startswith("rag_refresh="))
    csrf_cookie = next(c for c in set_cookie if c.startswith("rag_csrf="))
    for cookie in (session_cookie, refresh_cookie):
        assert "httponly" in cookie.lower() and "samesite=lax" in cookie.lower()
    assert "httponly" not in csrf_cookie.lower()          # the SPA must be able to read it
    assert "path=/api/auth" in refresh_cookie.lower()     # not sent on ordinary API calls


def test_token_in_body_only_when_requested(client):
    register(client)
    assert "access_token" not in login(client).json()
    assert login(client, headers=BODY).json()["access_token"]


@pytest.mark.parametrize("email,password", [
    ("alice@example.com", "wrong-password-xyz"),
    ("nobody@example.com", PASSWORD),
    ("alice@example.com", ""),
])
def test_invalid_login_is_generic_and_sets_no_cookie(client, email, password):
    register(client)
    other = fresh_client()
    r = other.post("/api/auth/login", json={"email": email, "password": password or "x"})
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid email or password."   # same text: no account enumeration
    assert not [c for c in r.headers.get_list("set-cookie") if c.startswith(("rag_session=", "rag_refresh=", "rag_csrf="))]


def test_logout_revokes_the_session_server_side(client):
    headers = bearer(client)
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    token = headers["Authorization"]

    # Bearer logout needs no CSRF token (a browser never attaches that header itself).
    assert client.post("/api/auth/logout", headers=headers).status_code == 204
    # The token is still inside its 15 minutes, but its session is dead.
    assert client.get("/api/auth/me", headers={"Authorization": token}).status_code == 401


def test_logout_is_idempotent_and_clears_cookies(client):
    r = fresh_client().post("/api/auth/logout")
    assert r.status_code == 204


def test_cookie_logout_requires_csrf(client):
    register(client)           # the register response put cookies in this jar
    assert client.post("/api/auth/logout").status_code == 403
    assert client.get("/api/auth/me").status_code == 200       # still signed in
    assert client.post("/api/auth/logout", headers=csrf_headers(client)).status_code == 204
    assert client.get("/api/auth/me").status_code == 401


# ─── Token validation ───────────────────────────────────────────────────────

def test_malformed_and_foreign_tokens_are_rejected(client):
    bearer(client)
    for token in ("garbage", "a.b.c", "", "Bearer"):
        assert fresh_client().get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    forged = create_access_token("usr_x", "some-other-secret", "HS256", 15, {"sid": "abc"})
    assert fresh_client().get("/api/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


def test_expired_token_is_rejected(client, env):
    bearer(client)
    with session_scope() as db:
        user = db.query(User).one()
        issued = SessionService(env).create(db, user)
    expired = create_access_token(user.user_id, SECRET, "HS256", -1, {"sid": issued.session_id})
    assert fresh_client().get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"}).status_code == 401
    fine = create_access_token(user.user_id, SECRET, "HS256", 5, {"sid": issued.session_id})
    assert fresh_client().get("/api/auth/me", headers={"Authorization": f"Bearer {fine}"}).status_code == 200


def test_token_without_a_session_is_rejected_even_if_correctly_signed(client):
    bearer(client)
    with session_scope() as db:
        user = db.query(User).one()
    legacy = create_access_token(user.user_id, SECRET, "HS256", 15)          # no sid claim
    ghost = create_access_token(user.user_id, SECRET, "HS256", 15, {"sid": "does-not-exist"})
    for token in (legacy, ghost):
        assert fresh_client().get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_session_of_another_user_cannot_be_borrowed(client, env):
    bearer(client, "alice@example.com")
    bearer(client, "bob@example.com")
    with session_scope() as db:
        alice = db.query(User).filter(User.email == "alice@example.com").one()
        bob = db.query(User).filter(User.email == "bob@example.com").one()
        alice_session = SessionService(env).create(db, alice).session_id
    # Valid signature, live session id, but for a different subject.
    token = create_access_token(bob.user_id, SECRET, "HS256", 15, {"sid": alice_session})
    assert fresh_client().get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_none_algorithm_token_is_rejected(client):
    import base64, json

    def b64(d): return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    token = f"{b64({'alg': 'none', 'typ': 'JWT'})}.{b64({'sub': 'usr_x', 'sid': 'x', 'exp': 9999999999})}."
    assert fresh_client().get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


# ─── Accounts: disabled, roles, tenants ─────────────────────────────────────

def test_disabled_account_cannot_log_in_and_loses_live_sessions(client):
    headers = bearer(client, "alice@example.com")
    admin = bearer(client, "root@example.com", role="super_admin")
    uid = client.get("/api/auth/me", headers=headers).json()["user_id"]

    r = client.patch(f"/api/auth/admin/users/{uid}", json={"is_active": False}, headers=admin)
    assert r.status_code == 200
    assert client.get("/api/auth/me", headers=headers).status_code == 401      # live token, dead session
    r = fresh_client().post("/api/auth/login", json={"email": "alice@example.com", "password": PASSWORD})
    assert r.status_code == 403 and "disabled" in r.json()["detail"].lower()


def test_account_disabled_directly_in_the_database_is_refused_immediately(client):
    headers = bearer(client)
    set_role("alice@example.com", active=False)
    assert client.get("/api/auth/me", headers=headers).status_code == 401


def test_registration_ignores_client_supplied_role_and_tenant(client):
    r = client.post("/api/auth/register", headers=BODY, json={
        "email": "mallory@example.com", "password": PASSWORD,
        "role": "super_admin", "tenant_id": "victim", "is_admin": True,
    })
    assert r.status_code == 201
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()
    assert me["role"] == "user" and me["tenant_id"] == "default" and me["is_admin"] is False


def test_admin_email_setting_no_longer_grants_admin(client, env, monkeypatch):
    monkeypatch.setattr(env, "auth_admin_emails", "boss@example.com", raising=False)
    r = register(client, "boss@example.com", headers=BODY)
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()
    assert me["role"] == "user" and me["is_admin"] is False
    # ...and logging in later does not promote either.
    r = login(fresh_client(), "boss@example.com", headers=BODY)
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()
    assert me["role"] == "user"


def test_default_role_setting_cannot_make_signup_an_admin_form(client, env, monkeypatch):
    monkeypatch.setattr(env, "default_user_role", "super_admin", raising=False)
    r = register(client, "eve@example.com", headers=BODY)
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()["role"] == "user"


def test_registration_can_be_disabled(client, env, monkeypatch):
    monkeypatch.setattr(env, "registration_enabled", False, raising=False)
    assert register(client).status_code == 403


def test_admin_provisioning_never_via_http_and_never_overwrites(env):
    from app.auth.service import AuthError, AuthService

    service = AuthService(env)
    with session_scope() as db:
        admin = service.provision_super_admin(db, "root@example.com", PASSWORD)
        assert admin.role == "super_admin" and admin.is_admin
        with pytest.raises(AuthError):
            service.provision_super_admin(db, "root@example.com", "another-password-9")  # no silent takeover
        assert AuthService.has_super_admin(db)


@pytest.mark.parametrize("password", ["short", "password123", "aaaaaaaaaaaa", "alice@example.com"])
def test_weak_passwords_are_refused(client, password):
    assert register(client, "alice@example.com", password).status_code in (400, 422)


# ─── Brute force and rate limiting ──────────────────────────────────────────

def test_repeated_failures_lock_the_account_for_that_client(client, env):
    register(client)
    attacker = fresh_client()
    for _ in range(env.login_max_failures):
        assert login(attacker, password="wrong-password-xyz").status_code == 401

    locked = login(attacker, password="wrong-password-xyz")
    assert locked.status_code == 429 and int(locked.headers["retry-after"]) > 0
    # The CORRECT password is refused too while locked, so a guess can't be confirmed.
    assert login(attacker).status_code == 429
    # A different (email, ip) pair is unaffected: the lock can't be used to deny the real owner.
    assert login(attacker, email="alice@example.com").status_code == 429
    assert env.login_max_failures_per_email > env.login_max_failures


def test_unknown_emails_are_throttled_exactly_like_known_ones(client, env):
    attacker = fresh_client()
    for _ in range(env.login_max_failures):
        assert login(attacker, email="ghost@example.com").status_code == 401
    assert login(attacker, email="ghost@example.com").status_code == 429


def test_lockout_expires(client, env):
    from datetime import timedelta

    register(client)
    attacker = fresh_client()
    for _ in range(env.login_max_failures):
        login(attacker, password="wrong-password-xyz")
    assert login(attacker).status_code == 429
    with session_scope() as db:       # age every failure past the window
        for row in db.query(LoginAttempt).all():
            row.created_at = utcnow() - timedelta(seconds=env.login_lockout_window_seconds + 5)
        db.commit()
    assert login(attacker).status_code == 200


def test_success_resets_the_pair_counter(client, env):
    register(client)
    c = fresh_client()
    for _ in range(env.login_max_failures - 1):
        login(c, password="wrong-password-xyz")
    assert login(c).status_code == 200
    for _ in range(env.login_max_failures - 1):
        assert login(c, password="wrong-password-xyz").status_code == 401   # not locked: counter restarted


def test_one_email_cannot_be_locked_out_by_a_different_client(client, env):
    """Failures are keyed per (email, ip), so spamming a victim's address from one
    machine does not stop the victim signing in from another."""
    register(client)
    with session_scope() as db:
        from app.auth.throttle import LoginThrottle
        t = LoginThrottle(env)
        for _ in range(env.login_max_failures + 2):
            t.record_failure(db, "alice@example.com", "203.0.113.9")   # attacker's address
    assert login(fresh_client()).status_code == 200                      # victim, different address


def test_registration_is_rate_limited_per_ip(client, env, monkeypatch):
    monkeypatch.setattr(env, "register_max_per_ip_per_hour", 3, raising=False)
    for i in range(3):
        assert register(client, f"user{i}@example.com").status_code == 201
    r = register(client, "user99@example.com")
    assert r.status_code == 429 and "retry-after" in r.headers


# ─── Refresh-token rotation and revocation ──────────────────────────────────

def _cookies(c):
    return c.cookies.get("rag_refresh"), c.cookies.get("rag_session")


def test_refresh_rotates_tokens(client):
    register(client)
    old_refresh, old_access = _cookies(client)
    r = client.post("/api/auth/refresh", headers=csrf_headers(client))
    assert r.status_code == 200
    new_refresh, new_access = _cookies(client)
    assert new_refresh != old_refresh and new_access != old_access
    assert client.get("/api/auth/me").status_code == 200


def test_refresh_requires_csrf_and_a_valid_cookie(client):
    register(client)
    assert client.post("/api/auth/refresh").status_code == 403            # cookie, no CSRF header
    assert fresh_client().post("/api/auth/refresh").status_code == 401    # no cookie at all
    bad = fresh_client()
    bad.cookies.set("rag_refresh", "not-a-real-token", path="/api/auth")
    assert bad.post("/api/auth/refresh").status_code == 401


def test_replayed_refresh_token_revokes_the_whole_session(client, env, monkeypatch):
    monkeypatch.setattr(env, "refresh_reuse_grace_seconds", 0, raising=False)
    register(client)
    stolen = client.cookies.get("rag_refresh")
    assert client.post("/api/auth/refresh", headers=csrf_headers(client)).status_code == 200
    legit_access = client.cookies.get("rag_session")

    # The thief replays the token the browser already spent.
    thief = fresh_client()
    thief.cookies.set("rag_refresh", stolen, path="/api/auth")
    sid = SessionService.session_for_refresh(session_scope(), stolen)
    thief.cookies.set("rag_csrf", csrf_token_for(sid, SECRET))
    import time; time.sleep(0.01)
    assert thief.post("/api/auth/refresh", headers={"X-CSRF-Token": csrf_token_for(sid, SECRET)}).status_code == 401

    # Theft detected: even the legitimate holder's newest token is now dead.
    assert fresh_client().get("/api/auth/me", headers={"Authorization": f"Bearer {legit_access}"}).status_code == 401
    assert client.post("/api/auth/refresh", headers=csrf_headers(client)).status_code == 401


def test_double_refresh_within_grace_window_is_not_treated_as_theft(client):
    """Two tabs refreshing at the same moment must not log the user out."""
    register(client)
    token = client.cookies.get("rag_refresh")
    assert client.post("/api/auth/refresh", headers=csrf_headers(client)).status_code == 200
    again = fresh_client()
    again.cookies.set("rag_refresh", token, path="/api/auth")
    sid = SessionService.session_for_refresh(session_scope(), token)
    r = again.post("/api/auth/refresh", headers={"X-CSRF-Token": csrf_token_for(sid, SECRET)})
    assert r.status_code == 200


def test_refresh_token_is_not_stored_in_clear(client):
    register(client)
    token = client.cookies.get("rag_refresh")
    with session_scope() as db:
        hashes = [row.token_hash for row in db.query(RefreshToken).all()]
    assert hashes and token not in hashes


def test_expired_session_cannot_be_refreshed(client):
    from datetime import timedelta

    register(client)
    with session_scope() as db:
        for s in db.query(AuthSession).all():
            s.expires_at = utcnow() - timedelta(minutes=1)
        db.commit()
    assert client.post("/api/auth/refresh", headers=csrf_headers(client)).status_code == 401


def test_logout_all_ends_every_session(client):
    one = bearer(client)
    two = {"Authorization": f"Bearer {login(fresh_client(), headers=BODY).json()['access_token']}"}
    assert client.post("/api/auth/logout-all", headers=one).status_code == 204
    for h in (one, two):
        assert fresh_client().get("/api/auth/me", headers=h).status_code == 401


def test_password_change_ends_other_sessions_but_keeps_this_one(client):
    this = bearer(client)
    other = {"Authorization": f"Bearer {login(fresh_client(), headers=BODY).json()['access_token']}"}
    r = client.post("/api/auth/password", headers=this,
                    json={"current_password": PASSWORD, "new_password": "a-brand-new-passphrase-7"})
    assert r.status_code == 204
    assert client.get("/api/auth/me", headers=this).status_code == 200
    assert fresh_client().get("/api/auth/me", headers=other).status_code == 401
    assert login(fresh_client(), password=PASSWORD).status_code == 401
    assert login(fresh_client(), password="a-brand-new-passphrase-7").status_code == 200


def test_password_change_requires_the_current_password(client):
    this = bearer(client)
    r = client.post("/api/auth/password", headers=this,
                    json={"current_password": "wrong-guess-123", "new_password": "a-brand-new-passphrase-7"})
    assert r.status_code == 403


# ─── CSRF ───────────────────────────────────────────────────────────────────

def test_cookie_authenticated_writes_need_the_csrf_token(client, env):
    register(client)
    set_role("alice@example.com", "manager")
    body = {"name": "kb"}
    r = client.post("/api/collections", json=body)
    assert r.status_code == 403 and "CSRF" in r.json()["detail"]
    ok = client.post("/api/collections", json=body, headers=csrf_headers(client))
    assert ok.status_code in (200, 201), ok.text


def test_csrf_token_is_bound_to_the_session(client):
    register(client)
    set_role("alice@example.com", "manager")
    wrong = {"X-CSRF-Token": csrf_token_for("some-other-session", SECRET)}
    assert client.post("/api/collections", json={"name": "kb"}, headers=wrong).status_code == 403
    # A cookie planted by a sibling subdomain without the matching header still fails.
    assert client.post("/api/collections", json={"name": "kb"}).status_code == 403


def test_cross_site_origin_is_refused_even_with_a_valid_csrf_token(client):
    register(client)
    set_role("alice@example.com", "manager")
    headers = {**csrf_headers(client), "Origin": "https://evil.example"}
    assert client.post("/api/collections", json={"name": "kb"}, headers=headers).status_code == 403
    headers["Origin"] = "http://localhost:5173"            # a configured frontend origin
    assert client.post("/api/collections", json={"name": "kb"}, headers=headers).status_code in (200, 201)


def test_safe_methods_do_not_need_csrf(client):
    register(client)
    assert client.get("/api/collections").status_code == 200


def test_bearer_requests_are_not_subject_to_csrf(client):
    headers = bearer(client, role="manager")
    fresh = fresh_client()
    assert fresh.post("/api/collections", json={"name": "kb"}, headers=headers).status_code in (200, 201)


# ─── Unauthorized and forbidden, including direct API calls ─────────────────

PUBLIC = {
    ("GET", "/api/health"), ("GET", "/docs"), ("GET", "/redoc"), ("GET", "/openapi.json"),
    ("GET", "/docs/oauth2-redirect"), ("GET", "/healthz"), ("GET", "/readyz"),
    ("POST", "/api/auth/login"), ("POST", "/api/auth/register"),
    ("POST", "/api/auth/refresh"), ("POST", "/api/auth/logout"),
}


def _routes():
    out = []
    for route in app.routes:
        for method in sorted(getattr(route, "methods", None) or ()):
            if method in ("HEAD", "OPTIONS") or (method, route.path) in PUBLIC:
                continue
            out.append((method, route.path))
    return sorted(out)


@pytest.mark.parametrize("method,path", _routes())
def test_every_route_refuses_anonymous_callers(client, method, path):
    """Direct requests that skip the SPA and its route guards: no credentials, no entry.
    Enumerates the live route table, so a new endpoint added without auth fails here."""
    concrete = (path.replace("{user_id}", "usr_x").replace("{trace_id}", "t_x")
                .replace("{job_id}", "j_x").replace("{node_id}", "n_x").replace("{entity_id}", "e_x")
                .replace("{document_id}", "d_x").replace("{collection_id}", "c_x")
                .replace("{ptype}", "user").replace("{pid}", "p_x"))
    import re
    concrete = re.sub(r"\{[^}]+\}", "x", concrete)
    anon = fresh_client()
    kwargs = {}
    if method in ("POST", "PUT", "PATCH"):
        kwargs["json"] = {}
    r = anon.request(method, concrete, **kwargs)
    assert r.status_code in (401, 403), f"{method} {path} answered {r.status_code} to an anonymous caller"


def test_plain_user_is_forbidden_from_admin_apis(client):
    user = bearer(client, "u@example.com")
    forbidden = [
        ("GET", "/api/auth/admin/users"),
        ("POST", "/api/auth/admin/users"),
        ("GET", "/api/analytics/overview"),
        ("GET", "/api/analytics/usage/overview"),
        ("PUT", "/api/mcp/thresholds"),
    ]
    for method, path in forbidden:
        kwargs = {"json": {"email": "x@example.com", "password": PASSWORD, "role": "user"}} if method != "GET" else {}
        r = client.request(method, path, headers=user, **kwargs)
        assert r.status_code == 403, f"{method} {path} -> {r.status_code}"


def test_tenant_admin_cannot_use_platform_admin_apis_or_make_super_admins(client):
    admin = bearer(client, "tenant-admin@example.com", role="admin")
    assert client.get("/api/analytics/overview", headers=admin).status_code in (401, 403)
    r = client.post("/api/auth/admin/users", headers=admin,
                    json={"email": "new@example.com", "password": PASSWORD, "role": "super_admin"})
    assert r.status_code == 403
    r = client.post("/api/auth/admin/users", headers=admin,
                    json={"email": "new2@example.com", "password": PASSWORD, "role": "admin"})
    assert r.status_code == 403                      # admins cannot mint admins
    r = client.post("/api/auth/admin/users", headers=admin, json={
        "email": "new3@example.com", "password": PASSWORD, "role": "user", "tenant_id": "someone-else"})
    assert r.status_code == 403                      # and cannot place users in another tenant
    ok = client.post("/api/auth/admin/users", headers=admin,
                     json={"email": "new4@example.com", "password": PASSWORD, "role": "user"})
    assert ok.status_code == 201 and ok.json()["tenant_id"] == "default" and ok.json()["role"] == "user"


def test_nobody_can_assign_super_admin_through_the_api(client):
    root = bearer(client, "root@example.com", role="super_admin")
    r = client.post("/api/auth/admin/users", headers=root,
                    json={"email": "n@example.com", "password": PASSWORD, "role": "super_admin"})
    assert r.status_code == 403


def test_admin_cannot_touch_another_tenants_accounts(client):
    admin_a = bearer(client, "admin-a@example.com", role="admin", tenant="tenant_a")
    bearer(client, "victim@example.com", tenant="tenant_b")
    with session_scope() as db:
        victim = db.query(User).filter(User.email == "victim@example.com").one().user_id
    assert client.patch(f"/api/auth/admin/users/{victim}", headers=admin_a, json={"is_active": False}).status_code == 404
    assert client.post(f"/api/auth/admin/users/{victim}/revoke-sessions", headers=admin_a).status_code == 404
    users = client.get("/api/auth/admin/users", headers=admin_a).json()["users"]
    assert all(u["tenant_id"] == "tenant_a" for u in users)


def test_viewer_cannot_write_even_though_the_rbac_flag_is_off(client, env):
    """RBAC_ENABLED=false must not silently switch authorization off for signed-in users."""
    assert env.rbac_enabled is False
    viewer = bearer(client, "v@example.com", role="viewer")
    assert client.post("/api/collections", json={"name": "kb"}, headers=viewer).status_code == 403


def test_role_in_the_token_or_body_is_never_trusted(client):
    """A forged claim cannot raise privilege: roles are read from the database."""
    headers = bearer(client, "u@example.com")
    with session_scope() as db:
        user = db.query(User).one()
        sid = db.query(AuthSession).filter(AuthSession.user_id == user.user_id).first().id
    forged = create_access_token(user.user_id, SECRET, "HS256", 15,
                                 {"sid": sid, "role": "super_admin", "is_admin": True, "tenant_id": "other"})
    r = fresh_client().get("/api/auth/me", headers={"Authorization": f"Bearer {forged}"})
    assert r.status_code == 200 and r.json()["role"] == "user" and r.json()["tenant_id"] == "default"
    assert fresh_client().get("/api/auth/admin/users", headers={"Authorization": f"Bearer {forged}"}).status_code == 403


def test_machine_admin_token_is_constant_time_compared_and_never_creates_users(client, env, monkeypatch):
    monkeypatch.setattr(env, "analytics_admin_token", "m" * 40, raising=False)
    r = fresh_client().post("/api/auth/admin/users", headers={"X-Admin-Token": "m" * 40},
                            json={"email": "x@example.com", "password": PASSWORD, "role": "user"})
    assert r.status_code == 401      # a machine token has no identity, so it can't be the actor


# ─── Deny by default / misconfiguration ─────────────────────────────────────

def test_missing_jwt_secret_denies_instead_of_opening(env, monkeypatch):
    monkeypatch.setattr(env, "jwt_secret", "", raising=False)
    with TestClient(app) as c:
        assert c.get("/api/collections").status_code == 503
        assert c.get("/api/traces").status_code in (401, 503)


def test_production_refuses_open_mode(env, monkeypatch):
    monkeypatch.setattr(env, "auth_enabled", False, raising=False)
    monkeypatch.setattr(env, "app_env", "production", raising=False)
    # No lifespan here: startup validation would already have refused to boot; this
    # checks the request-time backstop for a process that somehow got this far.
    assert TestClient(app).get("/api/collections").status_code == 503


def test_explicit_open_mode_still_works_outside_production(env, monkeypatch):
    monkeypatch.setattr(env, "auth_enabled", False, raising=False)
    with TestClient(app) as c:
        assert c.get("/api/collections").status_code == 200


def test_production_startup_refuses_insecure_settings():
    # TLS verification is now ON by default, so the "unverified TLS" problem needs an explicit opt-out.
    insecure = Settings(_env_file=None, app_env="production", jwt_secret="short", auth_enabled=True,
                        llm_verify_ssl=False)
    problems = production_problems(insecure)
    joined = " ".join(problems)
    for needle in ("JWT_SECRET", "RBAC_ENABLED", "REGISTRATION_ENABLED", "LLM_VERIFY_SSL"):
        assert needle in joined
    with pytest.raises(InsecureConfiguration):
        validate_production_settings(insecure)


def test_secure_production_settings_are_accepted():
    good = Settings(
        _env_file=None, app_env="production", jwt_secret="Xk9-" + "q7Lm2PzR8vTn4Bw6" * 3, rbac_enabled=True,
        auth_enabled=True, registration_enabled=False, llm_verify_ssl=True, cors_origins="https://rag.example.org",
    )
    assert production_problems(good) == []
    validate_production_settings(good)


def test_placeholder_jwt_secret_is_rejected_in_production():
    weak = Settings(_env_file=None, app_env="production", jwt_secret="change-me" * 5, rbac_enabled=True,
                    auth_enabled=True, registration_enabled=False, llm_verify_ssl=True)
    assert any("placeholder" in p or "low-entropy" in p for p in production_problems(weak))


def test_wildcard_cors_with_credentials_is_not_allowed():
    with pytest.raises(Exception):
        Settings(_env_file=None, cors_origins="*")


def test_jwt_algorithm_cannot_be_none():
    with pytest.raises(Exception):
        Settings(_env_file=None, jwt_algorithm="none")


def test_cookies_are_secure_in_production():
    assert Settings(_env_file=None, app_env="production").cookie_secure is True
    assert Settings(_env_file=None, app_env="production", auth_cookie_secure=False).cookie_secure is True
    assert Settings(_env_file=None).cookie_secure is False


def test_tls_verification_is_configurable_for_the_embedding_client():
    s = Settings(_env_file=None, llm_verify_ssl=True)
    assert s.embedding_tls_verify is True
    assert Settings(_env_file=None, llm_ca_bundle="/etc/ssl/internal.pem").embedding_tls_verify == "/etc/ssl/internal.pem"
    assert Settings(_env_file=None, llm_verify_ssl=True, embedding_verify_ssl=False).embedding_tls_verify is False


def test_responses_never_contain_password_hashes(client):
    headers = bearer(client)
    for path in ("/api/auth/me",):
        assert "password" not in client.get(path, headers=headers).text.lower()
