"""Who may see and change the guardrail policy, and what they can and cannot change."""
import pytest
from fastapi.testclient import TestClient

from app.audit.models import AuditEvent
from app.auth.models import User
from app.core.config import get_settings
from app.db.sql import reset_for_tests, session_scope
from app.guardrails import store
from app.guardrails.decisions import Reason, Stage, redacted, reject
from app.guardrails.service import reset_guardrails_for_tests
from app.main import app

PASSWORD = "correct-horse-battery-1"
SUPER = "root@example.com"


@pytest.fixture
def env(monkeypatch, tmp_path):
    reset_for_tests(f"sqlite:///{tmp_path / 'guardrail.db'}")
    reset_guardrails_for_tests(None)
    settings = get_settings()
    monkeypatch.setattr(settings, "jwt_secret", "test-secret-guardrail-admin-0123456789", raising=False)
    monkeypatch.setattr(settings, "auth_enabled", True, raising=False)
    monkeypatch.setattr(settings, "analytics_admin_token", "", raising=False)
    with TestClient(app) as client:
        yield client
    reset_guardrails_for_tests(None)


def make_user(client, email, role="user", tenant="tenant_a"):
    response = client.post("/api/auth/register", json={"email": email, "password": PASSWORD},
                           headers={"X-Token-Delivery": "body"})
    assert response.status_code == 201, response.text
    with session_scope() as db:
        user = db.query(User).filter(User.email == email).one()
        user.role = "super_admin" if email == SUPER else role
        user.is_admin = user.role in ("admin", "super_admin")
        user.tenant_id = tenant
        db.commit()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def event(tenant, reason=Reason.INJECTION_SUSPECTED, stage=Stage.INPUT):
    return store.record_event(reject(stage, reason, policy_version="1.0-x", score=0.9), tenant_id=tenant, user_id="u", trace_id="t")


# ── reading ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path", ["/api/guardrails/policy", "/api/guardrails/summary", "/api/guardrails/events"])
def test_anonymous_callers_are_refused(env, path):
    assert env.get(path).status_code == 401


@pytest.mark.parametrize("role", ["viewer", "user"])
@pytest.mark.parametrize("path", ["/api/guardrails/policy", "/api/guardrails/summary", "/api/guardrails/events"])
def test_ordinary_users_cannot_read_guardrail_operations(env, role, path):
    h = make_user(env, f"{role}@example.com", role)
    assert env.get(path, headers=h).status_code == 403


def test_a_manager_can_read_the_policy_in_force_with_what_is_locked_and_tunable(env):
    h = make_user(env, "mgr@example.com", "manager")
    body = env.get("/api/guardrails/policy", headers=h).json()
    assert body["policy"]["enabled"] is True and body["policy"]["redact_secrets"] is True
    assert {"enabled", "redact_secrets", "recheck_chunk_authorization"} <= set(body["locked"])
    assert "max_query_chars" in body["tenant_tunable"] and "redact_secrets" not in body["tenant_tunable"]
    assert body["version"] and body["master_switch"] is True


# ── tenant policy: tighten only ───────────────────────────────────────────────

def test_a_manager_cannot_change_policy(env):
    h = make_user(env, "mgr@example.com", "manager")
    r = env.put("/api/guardrails/policy/tenants/tenant_a", json={"overrides": {"max_query_chars": 1000}}, headers=h)
    assert r.status_code == 403


def test_a_tenant_admin_can_tighten_their_own_tenant_and_the_version_changes(env):
    h = make_user(env, "admin@example.com", "admin")
    before = env.get("/api/guardrails/policy", headers=h).json()
    r = env.put("/api/guardrails/policy/tenants/tenant_a", headers=h,
                json={"overrides": {"max_query_chars": 1000, "injection_action": "reject", "redact_pii": True}})
    assert r.status_code == 200, r.text
    after = env.get("/api/guardrails/policy", headers=h).json()
    assert after["policy"]["max_query_chars"] == 1000 and after["policy"]["injection_action"] == "reject"
    assert after["version"] != before["version"] and after["revisions"]["tenant"] == 1


def test_a_tenant_admin_cannot_touch_another_tenant(env):
    h = make_user(env, "admin@example.com", "admin")
    r = env.put("/api/guardrails/policy/tenants/tenant_b", json={"overrides": {"max_query_chars": 1000}}, headers=h)
    assert r.status_code == 403


@pytest.mark.parametrize("overrides,fragment", [
    ({"redact_secrets": False}, "locked"),
    ({"enabled": False}, "locked"),
    ({"recheck_chunk_authorization": False}, "locked"),
    ({"guard_timeout_seconds": 10.0}, "platform administrator"),
    ({"semantic_classifier_enabled": True}, "platform administrator"),
    ({"max_query_chars": 10}, "between"),
    ({"injection_action": "never"}, "one of"),
    ({"unknown_key": 1}, "not a tunable"),
])
def test_a_tenant_admin_cannot_disable_or_invent_security_settings(env, overrides, fragment):
    h = make_user(env, "admin@example.com", "admin")
    r = env.put("/api/guardrails/policy/tenants/tenant_a", json={"overrides": overrides}, headers=h)
    assert r.status_code == 422 and fragment in r.json()["detail"]


def test_a_tenant_value_that_would_loosen_the_platform_setting_is_refused(env):
    sa = make_user(env, SUPER, tenant="platform")
    assert env.put("/api/guardrails/policy/global", json={"overrides": {"max_query_chars": 2000}}, headers=sa).status_code == 200
    h = make_user(env, "admin@example.com", "admin")
    loosen = env.put("/api/guardrails/policy/tenants/tenant_a", json={"overrides": {"max_query_chars": 6000}}, headers=h)
    assert loosen.status_code == 422 and "loosen" in loosen.json()["detail"]
    tighten = env.put("/api/guardrails/policy/tenants/tenant_a", json={"overrides": {"max_query_chars": 1500}}, headers=h)
    assert tighten.status_code == 200


# ── global policy: platform administrator only ────────────────────────────────

def test_only_a_super_admin_account_can_change_the_global_policy(env):
    admin = make_user(env, "admin@example.com", "admin")
    sa = make_user(env, SUPER, tenant="platform")
    assert env.put("/api/guardrails/policy/global", json={"overrides": {"max_query_chars": 3000}}, headers=admin).status_code == 403
    r = env.put("/api/guardrails/policy/global", json={"overrides": {"max_query_chars": 3000, "stream_policy": "buffered"}}, headers=sa)
    assert r.status_code == 200 and r.json()["policy"]["stream_policy"] == "buffered"
    # ...and it applies to a tenant that has set nothing.
    assert env.get("/api/guardrails/policy", headers=admin).json()["policy"]["max_query_chars"] == 3000


def test_even_a_super_admin_cannot_switch_off_a_locked_control_through_the_api(env):
    sa = make_user(env, SUPER, tenant="platform")
    for key in ("enabled", "redact_secrets", "recheck_chunk_authorization"):
        r = env.put("/api/guardrails/policy/global", json={"overrides": {key: False}}, headers=sa)
        assert r.status_code == 422 and "locked" in r.json()["detail"]


def test_the_machine_token_cannot_change_policy(env, monkeypatch):
    monkeypatch.setattr(get_settings(), "analytics_admin_token", "machine-token-1234567890", raising=False)
    h = {"X-Admin-Token": "machine-token-1234567890"}
    assert env.get("/api/guardrails/policy", headers=h).status_code == 200       # may read
    assert env.put("/api/guardrails/policy/global", json={"overrides": {"max_query_chars": 3000}}, headers=h).status_code in (401, 403)
    assert env.put("/api/guardrails/policy/tenants/tenant_a", json={"overrides": {"max_query_chars": 3000}}, headers=h).status_code == 403


def test_policy_changes_are_written_to_the_audit_log_with_before_and_after(env):
    h = make_user(env, "admin@example.com", "admin")
    env.put("/api/guardrails/policy/tenants/tenant_a", json={"overrides": {"max_query_chars": 1000}}, headers=h)
    env.put("/api/guardrails/policy/tenants/tenant_a", json={"overrides": {"max_query_chars": 900}}, headers=h)
    with session_scope() as db:
        rows = db.query(AuditEvent).filter(AuditEvent.action == "guardrail.policy.update").order_by(AuditEvent.id).all()
    assert len(rows) == 2 and "1000" in rows[1].detail and rows[0].tenant_id == "tenant_a" and rows[1].outcome == "success"


# ── events: tenant-scoped, content-free, reviewable ───────────────────────────

def test_events_and_counts_are_confined_to_the_callers_tenant(env):
    event("tenant_a"), event("tenant_a", Reason.QUERY_TOO_LONG), event("tenant_b")
    a = make_user(env, "mgr_a@example.com", "manager", "tenant_a")
    events = env.get("/api/guardrails/events", headers=a).json()
    assert {e["tenant_id"] for e in events} == {"tenant_a"} and len(events) == 2
    assert env.get("/api/guardrails/summary", headers=a).json()["by_reason"] == {"injection_suspected": 1, "query_too_long": 1}
    # asking for another tenant's data by parameter changes nothing for a tenant-confined caller
    assert {e["tenant_id"] for e in env.get("/api/guardrails/events?tenant=tenant_b", headers=a).json()} == {"tenant_a"}


def test_the_platform_administrator_sees_every_tenant_and_can_filter(env):
    event("tenant_a"), event("tenant_b")
    sa = make_user(env, SUPER, tenant="platform")
    assert len(env.get("/api/guardrails/events", headers=sa).json()) == 2
    assert [e["tenant_id"] for e in env.get("/api/guardrails/events?tenant=tenant_b", headers=sa).json()] == ["tenant_b"]


def test_events_carry_reason_stage_and_policy_version_but_no_content(env):
    store.record_event(redacted(Stage.OUTPUT, Reason.SECRET_REDACTED, policy_version="1.2-abc", counts={"secret:aws_access_key": 1}),
                       tenant_id="tenant_a")
    a = make_user(env, "mgr_a@example.com", "manager", "tenant_a")
    e = env.get("/api/guardrails/events", headers=a).json()[0]
    assert (e["stage"], e["reason"], e["policy_version"]) == ("output", "secret_redacted", "1.2-abc")
    assert set(e) == {"id", "ts", "tenant_id", "trace_id", "stage", "action", "effective", "reason",
                      "policy_version", "latency_ms", "detail", "review"}


def test_reviewing_an_event_feeds_the_false_positive_rate_and_is_audited(env):
    first, second, third = event("tenant_a"), event("tenant_a"), event("tenant_a")
    admin = make_user(env, "admin@example.com", "admin", "tenant_a")
    assert env.post(f"/api/guardrails/events/{first}/review", json={"verdict": "false_positive"}, headers=admin).status_code == 200
    assert env.post(f"/api/guardrails/events/{second}/review", json={"verdict": "true_positive"}, headers=admin).status_code == 200
    s = env.get("/api/guardrails/summary", headers=admin).json()
    assert s["reviewed"] == {"true_positive": 1, "false_positive": 1} and s["false_positive_rate_reviewed"] == 0.5
    assert len(env.get("/api/guardrails/events?review=unreviewed", headers=admin).json()) == 1
    with session_scope() as db:
        assert db.query(AuditEvent).filter(AuditEvent.action == "guardrail.event.review").count() == 2


def test_an_admin_cannot_review_another_tenants_event_and_learns_nothing_about_it(env):
    foreign = event("tenant_b")
    admin = make_user(env, "admin@example.com", "admin", "tenant_a")
    r = env.post(f"/api/guardrails/events/{foreign}/review", json={"verdict": "false_positive"}, headers=admin)
    assert r.status_code == 404
    assert env.post("/api/guardrails/events/999999/review", json={"verdict": "false_positive"}, headers=admin).status_code == 404


def test_a_manager_cannot_review_and_a_bad_verdict_is_rejected(env):
    eid = event("tenant_a")
    mgr = make_user(env, "mgr@example.com", "manager", "tenant_a")
    assert env.post(f"/api/guardrails/events/{eid}/review", json={"verdict": "false_positive"}, headers=mgr).status_code == 403
    admin = make_user(env, "admin@example.com", "admin", "tenant_a")
    assert env.post(f"/api/guardrails/events/{eid}/review", json={"verdict": "maybe"}, headers=admin).status_code == 422


# ── the decision the chat endpoint takes follows the stored policy ────────────

def test_a_stored_tenant_policy_changes_what_the_service_enforces(env):
    from app.guardrails.service import get_guardrails
    admin = make_user(env, "admin@example.com", "admin", "tenant_a")
    env.put("/api/guardrails/policy/tenants/tenant_a", json={"overrides": {"max_query_chars": 300}}, headers=admin)
    svc = get_guardrails()
    svc.invalidate_policy()
    assert svc.check_input("x" * 400, tenant_id="tenant_a").decision.blocks
    assert not svc.check_input("x" * 400, tenant_id="tenant_b").decision.blocks     # another tenant is unaffected
