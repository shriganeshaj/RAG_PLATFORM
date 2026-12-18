"""Durable, versioned MCP quality-gate configuration (services/mcp/gate_config.py + /api/mcp/...)."""
from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.audit.models import AuditEvent
from app.core.config import get_settings
from app.db.sql import reset_for_tests, session_scope
from app.guardrails.service import reset_guardrails_for_tests
from app.main import app
from app.models.schemas import EvaluationMetrics, MCPThresholds
from app.services.mcp import gate_config
from app.services.mcp.mcp_service import MCPService
from test_guardrail_admin import make_user  # noqa: F401  (registers a user and returns auth headers)

BACKEND = Path(__file__).resolve().parent.parent


@pytest.fixture
def db(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'gate.db'}"
    reset_for_tests(url)
    gate_config.reset_for_tests()
    monkeypatch.setattr(get_settings(), "mcp_config_cache_ttl_s", 0.0, raising=False)
    yield url
    gate_config.reset_for_tests()


def T(p=0.0, f=0.5):
    return MCPThresholds(context_precision_min=p, faithfulness_min=f)


def metrics(faith, prec=1.0):
    return EvaluationMetrics(context_precision=prec, context_recall=1.0, faithfulness=faith, answer_relevance=1.0)


# ------------------------------------------------------------------------------ persistence / versions
def test_defaults_apply_until_something_is_saved(db):
    eff = gate_config.effective()
    assert eff.label == "env-defaults" and not eff.stale
    assert eff.thresholds.faithfulness_min == get_settings().mcp_faithfulness_min


def test_a_saved_configuration_survives_a_restart(db):
    saved = gate_config.save("platform", T(0.2, 0.7), updated_by="usr_root", reason="tighten after incident")
    assert saved.version == 1
    gate_config.reset_for_tests()                         # drop every in-process cache ...
    reset_for_tests(db)                                   # ... and reopen the same database (a new engine)
    eff = gate_config.effective()
    assert eff.label == "platform:v1"
    assert (eff.thresholds.context_precision_min, eff.thresholds.faithfulness_min) == (0.2, 0.7)


def test_a_separate_process_sees_the_same_configuration(db, tmp_path):
    gate_config.save("platform", T(0.1, 0.65), updated_by="usr_root")
    code = (
        "import sys; sys.path.insert(0, %r); import os\n"
        "os.environ['TELEMETRY_DB_URL'] = %r\n"
        "from app.services.mcp import gate_config\n"
        "e = gate_config.effective(); print(e.label, e.thresholds.faithfulness_min)"
    ) % (str(BACKEND), db)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert out.stdout.split()[-2:] == ["platform:v1", "0.65"], out.stdout + out.stderr


def test_every_change_is_a_new_version_and_the_history_is_complete(db):
    for i, f in enumerate((0.5, 0.6, 0.7), start=1):
        v = gate_config.save("platform", T(0.0, f), updated_by=f"usr_{i}", reason=f"change {i}")
        assert v.version == i
    hist = gate_config.history("platform")
    assert [h["version"] for h in hist] == [3, 2, 1]
    assert [h["active"] for h in hist] == [True, False, False]
    assert [h["updated_by"] for h in hist] == ["usr_3", "usr_2", "usr_1"]
    assert hist[0]["reason"] == "change 3" and hist[0]["config_id"] and len({h["config_id"] for h in hist}) == 3
    assert gate_config.current("platform").version == 3


# ------------------------------------------------------------------------------------------ validation
def test_the_safety_floor_cannot_be_crossed(db):
    floor = gate_config.faithfulness_floor()
    with pytest.raises(gate_config.GateConfigError):
        gate_config.save("platform", T(0.0, max(0.0, floor - 0.05)), updated_by="u")
    assert gate_config.current("platform") is None, "a rejected change must store nothing"
    gate_config.save("platform", T(0.0, floor), updated_by="u")


def test_out_of_range_values_never_reach_storage(db):
    with pytest.raises(Exception):
        MCPThresholds(context_precision_min=1.5, faithfulness_min=0.5)
    with pytest.raises(Exception):
        MCPThresholds(context_precision_min=0.0, faithfulness_min=float("nan"))


def test_a_tenant_may_only_tighten(db):
    gate_config.save("platform", T(0.2, 0.6), updated_by="root")
    with pytest.raises(gate_config.GateConfigError):
        gate_config.save("tenant:acme", T(0.2, 0.5), updated_by="a")              # faithfulness would loosen
    with pytest.raises(gate_config.GateConfigError):
        gate_config.save("tenant:acme", T(0.1, 0.7), updated_by="a")              # precision would loosen
    gate_config.save("tenant:acme", T(0.3, 0.8), updated_by="a")


def test_effective_is_the_stricter_of_platform_and_tenant_and_is_reclamped_on_read(db):
    gate_config.save("platform", T(0.0, 0.5), updated_by="root")
    gate_config.save("tenant:acme", T(0.0, 0.8), updated_by="a")
    assert gate_config.effective("acme").thresholds.faithfulness_min == 0.8
    assert gate_config.effective("other").thresholds.faithfulness_min == 0.5          # no override: platform
    gate_config.save("platform", T(0.0, 0.9), updated_by="root")                       # platform now stricter
    eff = gate_config.effective("acme")
    assert eff.thresholds.faithfulness_min == 0.9, "a tenant row can never loosen a later platform change"
    assert eff.label == "platform:v2|tenant:acme:v1"


# ----------------------------------------------------------------------------------------- concurrency
def test_concurrent_writers_get_distinct_versions_and_exactly_one_stays_active(db):
    errors, results = [], []

    def writer(i):
        try:
            results.append(gate_config.save("platform", T(0.0, 0.5 + i / 100), updated_by=f"w{i}").version)
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors, errors
    assert sorted(results) == list(range(1, 9)), results
    hist = gate_config.history("platform", 50)
    assert sum(1 for h in hist if h["active"]) == 1 and gate_config.current("platform").version == 8


def test_a_stale_expected_version_is_a_conflict_not_an_overwrite(db):
    gate_config.save("platform", T(0.0, 0.5), updated_by="a")
    gate_config.save("platform", T(0.0, 0.6), updated_by="b")
    with pytest.raises(gate_config.GateConfigConflict):
        gate_config.save("platform", T(0.0, 0.7), updated_by="c", expected_version=1)
    assert gate_config.current("platform").thresholds.faithfulness_min == 0.6
    assert gate_config.save("platform", T(0.0, 0.7), updated_by="c", expected_version=2).version == 3


def test_only_one_of_two_writers_holding_the_same_expected_version_wins(db):
    gate_config.save("platform", T(0.0, 0.5), updated_by="a")
    outcomes = []

    def go(f):
        try:
            gate_config.save("platform", T(0.0, f), updated_by="w", expected_version=1)
            outcomes.append("ok")
        except gate_config.GateConfigConflict:
            outcomes.append("conflict")

    ts = [threading.Thread(target=go, args=(0.6 + i / 100,)) for i in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert outcomes.count("ok") == 1 and outcomes.count("conflict") == 3, outcomes


# -------------------------------------------------------------------------------------- safe on failure
def test_an_unreadable_store_keeps_the_last_good_value_then_the_env_defaults(db, monkeypatch):
    monkeypatch.setattr(get_settings(), "mcp_config_cache_ttl_s", 0.0, raising=False)
    gate_config.save("platform", T(0.0, 0.8), updated_by="root")
    assert gate_config.effective().thresholds.faithfulness_min == 0.8
    monkeypatch.setattr(gate_config, "current", lambda scope: (_ for _ in ()).throw(RuntimeError("db down")))
    eff = gate_config.effective()
    assert eff.stale and eff.thresholds.faithfulness_min == 0.8, "must keep deciding with the last good value"
    gate_config._cache.clear()
    eff2 = gate_config.effective()
    assert eff2.stale and eff2.label == "env-defaults" and eff2.thresholds.faithfulness_min == get_settings().mcp_faithfulness_min


# ------------------------------------------------------------------------------- decisions use it
def test_decisions_use_the_stored_thresholds_per_tenant_and_name_the_version(db):
    gate_config.save("platform", T(0.0, 0.5), updated_by="root")
    gate_config.save("tenant:strict", T(0.0, 0.8), updated_by="a")
    mcp = MCPService(T(0.0, 0.0), use_store=True)               # the in-memory value is deliberately wrong
    m = metrics(faith=0.6)
    plain = mcp.decide(m)
    strict = mcp.decide(m, tenant_id="strict")
    assert plain.allow and plain.config_version == "platform:v1"
    assert (not strict.allow) and strict.reason == "low_faithfulness"
    assert strict.config_version == "platform:v1|tenant:strict:v1"
    assert strict.thresholds_applied["faithfulness_min"] == 0.8


def test_a_service_built_without_the_store_behaves_as_before(db):
    mcp = MCPService(T(0.0, 0.5))
    d = mcp.decide(metrics(0.4))
    assert not d.allow and d.config_version == "process-memory"


# ---------------------------------------------------------------------------------------- HTTP / authz
PASSWORD = "correct-horse-battery-1"


@pytest.fixture
def client(db, monkeypatch):
    reset_guardrails_for_tests(None)
    s = get_settings()
    monkeypatch.setattr(s, "jwt_secret", "test-secret-gate-config-0123456789", raising=False)
    monkeypatch.setattr(s, "auth_enabled", True, raising=False)
    monkeypatch.setattr(s, "analytics_admin_token", "", raising=False)
    from app.services.mcp import mcp_service

    monkeypatch.setattr(mcp_service, "_mcp_service", None)         # a fresh service wired to this test's store
    with TestClient(app) as c:
        yield c
    reset_guardrails_for_tests(None)


def test_platform_changes_need_a_super_admin_account_and_are_validated(client):
    root = make_user(client, "root@example.com", "super_admin", "default")
    admin = make_user(client, "ta@example.com", "admin", "tenant_a")
    body = {"context_precision_min": 0.1, "faithfulness_min": 0.6}
    assert client.put("/api/mcp/thresholds", json=body, headers=admin).status_code == 403
    assert client.put("/api/mcp/thresholds", json={**body, "faithfulness_min": 0.0}, headers=root).status_code == 422
    assert client.put("/api/mcp/thresholds", json={**body, "faithfulness_min": 1.2}, headers=root).status_code == 422
    assert client.put("/api/mcp/thresholds?reason=post-incident", json=body, headers=root).status_code == 200
    assert client.get("/api/mcp/thresholds", headers=root).json()["faithfulness_min"] == 0.6
    hist = client.get("/api/mcp/thresholds/versions", headers=root).json()["versions"]
    assert hist[0]["version"] == 1 and hist[0]["reason"] == "post-incident" and hist[0]["updated_by"]


def test_expected_version_gives_409_on_a_stale_write(client):
    root = make_user(client, "root2@example.com", "super_admin", "default")
    body = {"context_precision_min": 0.0, "faithfulness_min": 0.5}
    assert client.put("/api/mcp/thresholds?expected_version=0", json=body, headers=root).status_code == 200
    assert client.put("/api/mcp/thresholds?expected_version=0", json=body, headers=root).status_code == 409
    assert client.put("/api/mcp/thresholds?expected_version=1", json=body, headers=root).status_code == 200


def test_tenant_admins_confine_to_their_tenant_and_may_only_tighten(client):
    root = make_user(client, "root3@example.com", "super_admin", "default")
    ta = make_user(client, "ta3@example.com", "admin", "tenant_a")
    user = make_user(client, "u3@example.com", "user", "tenant_a")
    client.put("/api/mcp/thresholds", json={"context_precision_min": 0.0, "faithfulness_min": 0.5}, headers=root)
    strict = {"context_precision_min": 0.1, "faithfulness_min": 0.7}
    assert client.put("/api/mcp/thresholds/tenants/tenant_a", json=strict, headers=ta).status_code == 200
    assert client.put("/api/mcp/thresholds/tenants/tenant_b", json=strict, headers=ta).status_code == 403
    assert client.put("/api/mcp/thresholds/tenants/tenant_a", json={"context_precision_min": 0.0, "faithfulness_min": 0.4}, headers=ta).status_code == 422
    assert client.put("/api/mcp/thresholds/tenants/tenant_a", json=strict, headers=user).status_code == 403
    assert client.put("/api/mcp/thresholds/tenants/global", json=strict, headers=root).status_code == 422
    assert client.get("/api/mcp/thresholds/versions", headers=ta).status_code == 403          # platform history
    own = client.get("/api/mcp/thresholds/versions?tenant_id=tenant_a", headers=ta).json()
    assert own["versions"][0]["faithfulness_min"] == 0.7
    assert client.get("/api/mcp/thresholds/versions?tenant_id=tenant_b", headers=ta).status_code == 403
    eff = client.get("/api/mcp/thresholds/effective?tenant_id=tenant_b", headers=ta).json()
    assert eff["tenant_id"] == "tenant_a" and eff["faithfulness_min"] == 0.7, "a tenant admin only ever sees their own tenant"


def test_changes_land_in_the_audit_log_with_before_and_after(client):
    root = make_user(client, "root4@example.com", "super_admin", "default")
    client.put("/api/mcp/thresholds", json={"context_precision_min": 0.0, "faithfulness_min": 0.5}, headers=root)
    client.put("/api/mcp/thresholds", json={"context_precision_min": 0.0, "faithfulness_min": 0.65}, headers=root)
    with session_scope() as sdb:
        events = sdb.query(AuditEvent).filter(AuditEvent.action == "mcp.thresholds.update").order_by(AuditEvent.id).all()
    assert len(events) == 2 and '"faithfulness_min": 0.5' in events[1].detail and '"faithfulness_min": 0.65' in events[1].detail
