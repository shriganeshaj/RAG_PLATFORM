"""
Saved chat history: round trip, and the privacy property that matters most — one
account can never see, change or delete another account's conversations, and an
administrator is not an exception.
"""
import pytest
from fastapi.testclient import TestClient

from app.auth.models import User
from app.core.config import get_settings
from app.db import conversations as store
from app.db.sql import reset_for_tests, session_scope
from app.main import app

PASSWORD = "Tr1cky-Horse-Battery-9x"


@pytest.fixture
def client(monkeypatch, tmp_path):
    reset_for_tests(f"sqlite:///{tmp_path / 'conv.db'}")
    settings = get_settings()
    monkeypatch.setattr(settings, "jwt_secret", "test-secret-conversations-0123456789", raising=False)
    monkeypatch.setattr(settings, "auth_enabled", True, raising=False)
    with TestClient(app) as c:
        yield c


def make_user(client, email, role="user"):
    response = client.post(
        "/api/auth/register", json={"email": email, "password": PASSWORD}, headers={"X-Token-Delivery": "body"},
    )
    assert response.status_code == 201, response.text
    with session_scope() as db:
        user = db.query(User).filter(User.email == email).one()
        user.role, user.is_admin = role, role in ("admin", "super_admin")
        db.commit()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


MSGS = [
    {"id": 1, "role": "user", "text": "What is MLOps?"},
    {"id": 2, "role": "bot", "text": "MLOps is ...", "sources": [{"chunk_id": "c1", "text": "x"}],
     "metrics": {"faithfulness": 0.9}, "traceId": "trace_1"},
]


def create(client, headers, **body):
    response = client.post("/api/conversations", json=body, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


# ─── Access ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("method,path", [
    ("GET", "/api/conversations"), ("POST", "/api/conversations"),
    ("GET", "/api/conversations/conv_x"), ("PUT", "/api/conversations/conv_x"),
    ("DELETE", "/api/conversations/conv_x"),
])
def test_anonymous_callers_are_refused(client, method, path):
    assert client.request(method, path, json={}).status_code == 401


# ─── Round trip ─────────────────────────────────────────────────────────────

def test_create_get_list_roundtrip_keeps_messages_exactly(client):
    alice = make_user(client, "alice@example.com")
    created = create(client, alice, title="MLOps questions", collection_id="coll_1", messages=MSGS)

    assert created["id"].startswith("conv_") and created["message_count"] == 2
    fetched = client.get(f"/api/conversations/{created['id']}", headers=alice).json()
    assert fetched["messages"] == MSGS
    assert fetched["title"] == "MLOps questions" and fetched["collection_id"] == "coll_1"

    listing = client.get("/api/conversations", headers=alice).json()
    assert listing["total"] == 1
    assert "messages" not in listing["conversations"][0]  # the list is light
    assert listing["conversations"][0]["message_count"] == 2


def test_update_replaces_messages_and_bumps_the_time_leaving_other_fields(client):
    alice = make_user(client, "alice@example.com")
    cid = create(client, alice, title="First", collection_id="c1", messages=MSGS[:1])["id"]
    before = client.get(f"/api/conversations/{cid}", headers=alice).json()

    updated = client.put(f"/api/conversations/{cid}", json={"messages": MSGS}, headers=alice).json()

    assert updated["message_count"] == 2 and updated["messages"] == MSGS
    assert updated["title"] == "First" and updated["collection_id"] == "c1"
    assert updated["updated_at"] >= before["updated_at"]


def test_rename_does_not_touch_messages(client):
    alice = make_user(client, "alice@example.com")
    cid = create(client, alice, messages=MSGS)["id"]
    renamed = client.put(f"/api/conversations/{cid}", json={"title": "  A   better\n title "}, headers=alice).json()
    assert renamed["title"] == "A better title"
    assert renamed["messages"] == MSGS


def test_list_is_newest_first_and_paginates(client):
    alice = make_user(client, "alice@example.com")
    ids = [create(client, alice, title=f"chat {i}")["id"] for i in range(3)]
    client.put(f"/api/conversations/{ids[0]}", json={"title": "touched"}, headers=alice)  # now newest

    listing = client.get("/api/conversations?limit=2&offset=0", headers=alice).json()
    assert listing["total"] == 3
    assert [c["id"] for c in listing["conversations"]] == [ids[0], ids[2]]
    assert len(client.get("/api/conversations?limit=2&offset=2", headers=alice).json()["conversations"]) == 1


def test_delete_removes_it(client):
    alice = make_user(client, "alice@example.com")
    cid = create(client, alice)["id"]
    assert client.delete(f"/api/conversations/{cid}", headers=alice).status_code == 204
    assert client.get(f"/api/conversations/{cid}", headers=alice).status_code == 404
    assert client.delete(f"/api/conversations/{cid}", headers=alice).status_code == 404


def test_a_blank_title_falls_back_to_a_default(client):
    alice = make_user(client, "alice@example.com")
    assert create(client, alice, title="   ")["title"] == "New chat"


# ─── Privacy ────────────────────────────────────────────────────────────────

def test_other_users_cannot_see_change_or_delete_someones_conversation(client):
    alice = make_user(client, "alice@example.com")
    bob = make_user(client, "bob@example.com")
    cid = create(client, alice, title="alice secret", messages=MSGS)["id"]

    assert client.get(f"/api/conversations/{cid}", headers=bob).status_code == 404
    assert client.put(f"/api/conversations/{cid}", json={"title": "pwned"}, headers=bob).status_code == 404
    assert client.delete(f"/api/conversations/{cid}", headers=bob).status_code == 404
    assert client.get("/api/conversations", headers=bob).json()["total"] == 0

    still = client.get(f"/api/conversations/{cid}", headers=alice).json()
    assert still["title"] == "alice secret" and still["messages"] == MSGS


@pytest.mark.parametrize("role", ["admin", "super_admin"])
def test_administrators_cannot_read_other_peoples_chats(client, role):
    alice = make_user(client, "alice@example.com")
    admin = make_user(client, f"{role}@example.com", role)
    cid = create(client, alice, messages=MSGS)["id"]

    assert client.get(f"/api/conversations/{cid}", headers=admin).status_code == 404
    assert client.delete(f"/api/conversations/{cid}", headers=admin).status_code == 404
    assert client.get("/api/conversations", headers=admin).json()["total"] == 0


def test_a_client_cannot_create_a_conversation_for_someone_else(client):
    alice = make_user(client, "alice@example.com")
    bob = make_user(client, "bob@example.com")
    created = client.post(
        "/api/conversations", json={"title": "x", "user_id": "someone-else", "tenant_id": "other"}, headers=bob,
    ).json()
    assert client.get(f"/api/conversations/{created['id']}", headers=alice).status_code == 404
    assert client.get(f"/api/conversations/{created['id']}", headers=bob).status_code == 200


# ─── Validation and limits ──────────────────────────────────────────────────

def test_malformed_messages_are_rejected(client):
    alice = make_user(client, "alice@example.com")
    assert client.post("/api/conversations", json={"messages": "nope"}, headers=alice).status_code == 422
    assert client.post("/api/conversations", json={"messages": ["a"]}, headers=alice).status_code == 422
    bad_role = client.post("/api/conversations", json={"messages": [{"role": "system", "text": "x"}]}, headers=alice)
    assert bad_role.status_code == 422


def test_too_many_messages_are_refused(client, monkeypatch):
    monkeypatch.setattr(store, "MAX_MESSAGES", 3)
    alice = make_user(client, "alice@example.com")
    many = [{"role": "user", "text": str(i)} for i in range(4)]
    assert client.post("/api/conversations", json={"messages": many}, headers=alice).status_code == 413


def test_an_oversized_conversation_is_refused_and_the_saved_one_is_untouched(client, monkeypatch):
    monkeypatch.setattr(store, "MAX_MESSAGES_BYTES", 500)
    alice = make_user(client, "alice@example.com")
    cid = create(client, alice, messages=[{"role": "user", "text": "small"}])["id"]
    huge = [{"role": "user", "text": "x" * 2000}]
    assert client.put(f"/api/conversations/{cid}", json={"messages": huge}, headers=alice).status_code == 413
    assert client.get(f"/api/conversations/{cid}", headers=alice).json()["messages"][0]["text"] == "small"


def test_there_is_a_per_account_limit(client, monkeypatch):
    monkeypatch.setattr(store, "MAX_CONVERSATIONS_PER_USER", 2)
    alice = make_user(client, "alice@example.com")
    bob = make_user(client, "bob@example.com")
    create(client, alice)
    create(client, alice)
    assert client.post("/api/conversations", json={}, headers=alice).status_code == 409
    create(client, bob)  # another account's quota is its own


def test_pagination_bounds_are_validated(client):
    alice = make_user(client, "alice@example.com")
    assert client.get("/api/conversations?limit=0", headers=alice).status_code == 422
    assert client.get("/api/conversations?limit=1000", headers=alice).status_code == 422
