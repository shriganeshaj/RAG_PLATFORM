"""
A collection belongs to the person who created it: other ordinary users in the
workspace cannot see, open or change it; administrators can see everything in
their tenant; the owner can share it or take it private again.

Driven through the real app with real accounts (no mocked authorization), because
the property being protected is exactly the combination of listing, direct access
and ownership.
"""
import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.auth.models import User
from app.auth.rbac import Permission, Role, permissions_for
from app.core.config import get_settings
from app.db import metadata_store as metadata_store_module
from app.db.metadata_store import MetadataStore
from app.db.sql import reset_for_tests, session_scope
from app.main import app
from app.models.schemas import Collection
from app.services.observability import observability_service as obs_module

PASSWORD = "Tr1cky-Horse-Battery-9x"


class _Fake:
    def __getattr__(self, name):
        return lambda *a, **k: None


@pytest.fixture
def env(monkeypatch, tmp_path):
    reset_for_tests(f"sqlite:///{tmp_path / 'vis.db'}")
    settings = get_settings()
    monkeypatch.setattr(settings, "jwt_secret", "test-secret-collection-visibility-0123456789", raising=False)
    monkeypatch.setattr(settings, "auth_enabled", True, raising=False)
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"), raising=False)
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
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def create(client, headers, name="notes", **extra):
    response = client.post("/api/collections", json={"name": name, **extra}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def listed(client, headers):
    response = client.get("/api/collections", headers=headers)
    assert response.status_code == 200, response.text
    return {c["name"] for c in response.json()}


# ─── Creating ───────────────────────────────────────────────────────────────

def test_an_ordinary_user_can_create_a_collection_and_it_is_private_by_default(env):
    client, _ = env
    alice = make_user(client, "alice@example.com")
    created = create(client, alice)
    assert created["visibility"] == "private"
    assert created["owner_user_id"]


def test_a_viewer_cannot_create_a_collection(env):
    client, _ = env
    viewer = make_user(client, "viewer@example.com", "viewer")
    assert client.post("/api/collections", json={"name": "x"}, headers=viewer).status_code == 403


def test_anonymous_cannot_create_a_collection(env):
    client, _ = env
    assert client.post("/api/collections", json={"name": "x"}).status_code == 401


def test_user_may_create_but_not_manage_others_collections_in_the_matrix():
    assert Permission.KNOWLEDGE_BASE_CREATE in permissions_for(Role.USER)
    assert Permission.KNOWLEDGE_BASE_MANAGE not in permissions_for(Role.USER)
    assert Permission.KNOWLEDGE_BASE_CREATE not in permissions_for(Role.VIEWER)


# ─── Who can see it ────────────────────────────────────────────────────────

def test_other_users_do_not_see_someone_elses_collection(env):
    client, _ = env
    alice = make_user(client, "alice@example.com")
    bob = make_user(client, "bob@example.com")
    create(client, alice, "alice-private")
    create(client, bob, "bob-private")

    assert listed(client, alice) == {"alice-private"}
    assert listed(client, bob) == {"bob-private"}


def test_direct_access_to_someone_elses_collection_is_refused(env):
    client, _ = env
    alice = make_user(client, "alice@example.com")
    bob = make_user(client, "bob@example.com")
    cid = create(client, alice)["id"]

    assert client.get(f"/api/collections/{cid}", headers=bob).status_code in (403, 404)
    assert client.get(f"/api/documents?collection_id={cid}", headers=bob).status_code in (403, 404)
    assert client.get(f"/api/entities?collection_id={cid}", headers=bob).status_code in (403, 404)
    assert client.delete(f"/api/collections/{cid}", headers=bob).status_code in (403, 404)
    assert client.post("/api/summarize", json={"collection_id": cid}, headers=bob).status_code in (403, 404)
    chat = client.post("/api/chat", json={"collection_id": cid, "query": "hi"}, headers=bob)
    assert chat.status_code in (403, 404)


def test_the_owner_has_full_control_of_their_own_collection(env):
    client, store = env
    alice = make_user(client, "alice@example.com")
    cid = create(client, alice)["id"]

    assert client.get(f"/api/collections/{cid}", headers=alice).status_code == 200
    assert client.get(f"/api/documents?collection_id={cid}", headers=alice).status_code == 200
    assert client.delete(f"/api/collections/{cid}", headers=alice).status_code == 204
    assert store.get_collection(cid) is None


def test_a_tenant_admin_sees_every_collection_in_their_tenant(env):
    client, _ = env
    admin = make_user(client, "admin@example.com", "admin")
    alice = make_user(client, "alice@example.com")
    bob = make_user(client, "bob@example.com")
    a = create(client, alice, "alice-private")["id"]
    create(client, bob, "bob-private")

    assert listed(client, admin) == {"alice-private", "bob-private"}
    assert client.get(f"/api/collections/{a}", headers=admin).status_code == 200
    assert client.get(f"/api/documents?collection_id={a}", headers=admin).status_code == 200


def test_an_admin_of_another_tenant_sees_none_of_it(env):
    client, _ = env
    alice = make_user(client, "alice@example.com")
    other_admin = make_user(client, "other-admin@example.com", "admin", "tenant_b")
    cid = create(client, alice)["id"]

    assert listed(client, other_admin) == set()
    assert client.get(f"/api/collections/{cid}", headers=other_admin).status_code == 404


def test_collections_that_predate_ownership_stay_visible_to_the_workspace(env):
    client, store = env
    store.create_collection(Collection(id="coll_legacy", name="legacy", tenant_id="default", visibility="tenant"))
    bob = make_user(client, "bob@example.com")
    assert "legacy" in listed(client, bob)


# ─── Sharing ───────────────────────────────────────────────────────────────

def test_owner_can_share_with_the_workspace_and_take_it_back(env):
    client, _ = env
    alice = make_user(client, "alice@example.com")
    bob = make_user(client, "bob@example.com")
    cid = create(client, alice, "shared-notes")["id"]
    assert "shared-notes" not in listed(client, bob)

    shared = client.patch(f"/api/collections/{cid}/visibility", json={"visibility": "tenant"}, headers=alice)
    assert shared.status_code == 200 and shared.json()["visibility"] == "tenant"
    assert "shared-notes" in listed(client, bob)
    assert client.get(f"/api/documents?collection_id={cid}", headers=bob).status_code == 200

    client.patch(f"/api/collections/{cid}/visibility", json={"visibility": "private"}, headers=alice)
    assert "shared-notes" not in listed(client, bob)


def test_sharing_a_collection_lets_others_read_it_but_not_manage_or_delete_it(env):
    client, _ = env
    alice = make_user(client, "alice@example.com")
    bob = make_user(client, "bob@example.com")
    cid = create(client, alice, "shared-notes", visibility="tenant")["id"]

    assert client.delete(f"/api/collections/{cid}", headers=bob).status_code == 403
    assert client.patch(f"/api/collections/{cid}/visibility", json={"visibility": "private"}, headers=bob).status_code == 403
    assert client.get(f"/api/collections/{cid}/grants", headers=bob).status_code == 403


def test_only_someone_with_manage_rights_can_change_visibility(env):
    client, _ = env
    alice = make_user(client, "alice@example.com")
    bob = make_user(client, "bob@example.com")
    admin = make_user(client, "admin@example.com", "admin")
    cid = create(client, alice)["id"]

    assert client.patch(f"/api/collections/{cid}/visibility", json={"visibility": "tenant"}, headers=bob).status_code in (403, 404)
    assert client.patch(f"/api/collections/{cid}/visibility", json={"visibility": "tenant"}, headers=admin).status_code == 200


def test_an_invalid_visibility_is_rejected(env):
    client, _ = env
    alice = make_user(client, "alice@example.com")
    cid = create(client, alice)["id"]
    assert client.patch(f"/api/collections/{cid}/visibility", json={"visibility": "public"}, headers=alice).status_code == 422


def test_a_visibility_change_is_audited(env):
    from app import audit

    client, _ = env
    alice = make_user(client, "alice@example.com")
    cid = create(client, alice)["id"]
    client.patch(f"/api/collections/{cid}/visibility", json={"visibility": "tenant"}, headers=alice)

    events = audit.query_events(tenant_id="default", action="collection.visibility", limit=5)
    assert events and events[0]["target_id"] == cid
    assert events[0]["detail"] == {"before": "private", "after": "tenant"}
