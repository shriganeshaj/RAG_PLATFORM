"""
Admin endpoints are refused for anonymous callers and for normal users, end to
end through the real app — not just the dependency in isolation.

Regression guard: admin gating used to fall open when ANALYTICS_ADMIN_TOKEN was
blank, which left the account-management endpoints readable and writable by
anyone who could reach the API.
"""
import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.db.sql import reset_for_tests
from app.main import app

ADMIN_EMAIL = "boss@example.com"
USER_EMAIL = "peon@example.com"
PASSWORD = "correct-horse-battery-1"
BODY_TOKEN = {"X-Token-Delivery": "body"}


@pytest.fixture
def client(monkeypatch, tmp_path):
    # A fresh file-backed database per test: the app's telemetry writer thread and
    # request sessions must all see the same tables, which an in-memory SQLite
    # database does not guarantee across threads.
    reset_for_tests(f"sqlite:///{tmp_path / 'gate.db'}")
    settings = get_settings()
    monkeypatch.setattr(settings, "jwt_secret", "test-secret-for-admin-gate-0123456789", raising=False)
    monkeypatch.setattr(settings, "auth_enabled", True, raising=False)
    monkeypatch.setattr(settings, "analytics_admin_token", "", raising=False)
    with TestClient(app) as c:
        yield c


def _register(client, email):
    response = client.post(
        "/api/auth/register",
        json={"email": email, "password": PASSWORD, "display_name": email.split("@")[0]},
        headers=BODY_TOKEN,
    )
    if response.status_code == 409:  # already created by an earlier test in this session
        response = client.post(
            "/api/auth/login", json={"email": email, "password": PASSWORD}, headers=BODY_TOKEN,
        )
    assert response.status_code in (200, 201), response.text
    if email == ADMIN_EMAIL:
        # Administrators are provisioned out-of-band (scripts/provision_admin.py),
        # never by registering a magic address.
        from app.auth.models import User
        from app.db.sql import session_scope

        with session_scope() as db:
            user = db.query(User).filter(User.email == email).one()
            user.role, user.is_admin = "super_admin", True
            db.commit()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/auth/admin/users"),
    ("PATCH", "/api/auth/admin/users/usr_does_not_matter"),
    ("GET", "/api/analytics/usage/overview"),
    ("GET", "/api/analytics/overview"),
])
def test_anonymous_callers_are_refused_admin_endpoints(client, method, path):
    body = {"is_active": False} if method == "PATCH" else None
    response = client.request(method, path, json=body)
    assert response.status_code == 401


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/auth/admin/users"),
    ("GET", "/api/analytics/usage/overview"),
    ("GET", "/api/analytics/overview"),
])
def test_normal_user_is_refused_admin_endpoints(client, method, path):
    headers = _register(client, USER_EMAIL)
    response = client.request(method, path, headers=headers)
    assert response.status_code == 403


def test_admin_can_list_accounts(client):
    headers = _register(client, ADMIN_EMAIL)
    response = client.get("/api/auth/admin/users", headers=headers)
    assert response.status_code == 200
    assert any(u["email"] == ADMIN_EMAIL for u in response.json()["users"])


def test_normal_user_cannot_deactivate_another_account(client):
    _register(client, ADMIN_EMAIL)
    user_headers = _register(client, USER_EMAIL)
    users = client.get("/api/auth/admin/users", headers=_register(client, ADMIN_EMAIL)).json()["users"]
    victim = next(u for u in users if u["email"] == USER_EMAIL)

    response = client.patch(
        f"/api/auth/admin/users/{victim['user_id']}", json={"is_active": False}, headers=user_headers,
    )
    assert response.status_code == 403


# ─── Role administration ────────────────────────────────────────────────────
# ADMIN_EMAIL is bootstrapped as super_admin by the fixture's AUTH_ADMIN_EMAILS.

SUPER = ADMIN_EMAIL
ADMIN2 = "second-admin@example.com"
OTHER = "other@example.com"


def _user_id(client, headers, email):
    users = client.get("/api/auth/admin/users", headers=headers).json()["users"]
    return next(u["user_id"] for u in users if u["email"] == email)


def _set_role(client, headers, user_id, role):
    return client.patch(f"/api/auth/admin/users/{user_id}", json={"role": role}, headers=headers)


def test_bootstrap_account_is_super_admin(client):
    headers = _register(client, SUPER)
    me = client.get("/api/auth/me", headers=headers).json()
    assert me["role"] == "super_admin"
    assert me["is_admin"] is True


def test_super_admin_promotes_user_to_admin_and_revokes_it(client):
    super_h = _register(client, SUPER)
    user_h = _register(client, USER_EMAIL)
    uid = _user_id(client, super_h, USER_EMAIL)

    assert client.get("/api/auth/admin/users", headers=user_h).status_code == 403

    promoted = _set_role(client, super_h, uid, "admin")
    assert promoted.status_code == 200 and promoted.json()["role"] == "admin"
    assert client.get("/api/auth/admin/users", headers=user_h).status_code == 200

    revoked = _set_role(client, super_h, uid, "user")
    assert revoked.status_code == 200 and revoked.json()["role"] == "user"
    assert client.get("/api/auth/admin/users", headers=user_h).status_code == 403


def test_promoted_admin_persists_across_login(client):
    super_h = _register(client, SUPER)
    _register(client, USER_EMAIL)
    _set_role(client, super_h, _user_id(client, super_h, USER_EMAIL), "admin")

    login = client.post("/api/auth/login", json={"email": USER_EMAIL, "password": PASSWORD})
    assert login.json()["user"]["role"] == "admin"


def test_regular_admin_cannot_promote_users_to_admin(client):
    super_h = _register(client, SUPER)
    _register(client, ADMIN2)
    _register(client, OTHER)
    _set_role(client, super_h, _user_id(client, super_h, ADMIN2), "admin")
    admin_h = _register(client, ADMIN2)

    response = _set_role(client, admin_h, _user_id(client, super_h, OTHER), "admin")
    assert response.status_code == 403


def test_regular_admin_can_manage_ordinary_users(client):
    super_h = _register(client, SUPER)
    _register(client, ADMIN2)
    _register(client, OTHER)
    _set_role(client, super_h, _user_id(client, super_h, ADMIN2), "admin")
    admin_h = _register(client, ADMIN2)

    response = _set_role(client, admin_h, _user_id(client, super_h, OTHER), "manager")
    assert response.status_code == 200


def test_nobody_can_grant_super_admin_through_the_api(client):
    super_h = _register(client, SUPER)
    _register(client, OTHER)
    _register(client, ADMIN2)
    _set_role(client, super_h, _user_id(client, super_h, ADMIN2), "admin")
    admin_h = _register(client, ADMIN2)
    target = _user_id(client, super_h, OTHER)

    assert _set_role(client, super_h, target, "super_admin").status_code == 403
    assert _set_role(client, admin_h, target, "super_admin").status_code == 403


def test_nobody_can_change_their_own_role(client):
    super_h = _register(client, SUPER)
    self_id = _user_id(client, super_h, SUPER)
    assert _set_role(client, super_h, self_id, "user").status_code == 403


def test_normal_user_cannot_change_any_role(client):
    super_h = _register(client, SUPER)
    _register(client, OTHER)
    user_h = _register(client, USER_EMAIL)

    assert _set_role(client, user_h, _user_id(client, super_h, OTHER), "admin").status_code == 403
    assert _set_role(client, user_h, _user_id(client, super_h, USER_EMAIL), "admin").status_code == 403


def test_regular_admin_cannot_demote_another_admin(client):
    super_h = _register(client, SUPER)
    _register(client, ADMIN2)
    _register(client, OTHER)
    _set_role(client, super_h, _user_id(client, super_h, ADMIN2), "admin")
    _set_role(client, super_h, _user_id(client, super_h, OTHER), "admin")
    admin_h = _register(client, ADMIN2)

    response = _set_role(client, admin_h, _user_id(client, super_h, OTHER), "user")
    assert response.status_code == 403


def test_machine_token_cannot_change_roles(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "analytics_admin_token", "machine-token-xyz", raising=False)
    super_h = _register(client, SUPER)
    _register(client, OTHER)
    target = _user_id(client, super_h, OTHER)
    client.cookies.clear()  # the machine token must stand alone, not ride a login cookie
    response = client.patch(
        f"/api/auth/admin/users/{target}",
        json={"role": "admin"},
        headers={"X-Admin-Token": "machine-token-xyz"},
    )
    assert response.status_code == 401


def test_unknown_role_value_is_rejected(client):
    super_h = _register(client, SUPER)
    _register(client, OTHER)
    response = _set_role(client, super_h, _user_id(client, super_h, OTHER), "root")
    assert response.status_code == 400
