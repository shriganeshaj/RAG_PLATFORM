"""Typed decisions and the layered, validated, versioned policy."""
import pytest

from app.core.config import Settings
from app.guardrails.decisions import (
    Action, GuardrailDecision, Reason, Stage, abstain, allow, error, redacted, reject, strictest,
)
from app.guardrails.policy import (
    PLATFORM_TUNABLE, TENANT_TUNABLE, GuardrailPolicy, PolicyError, policy_from_settings, resolve_policy,
    validate_overrides,
)


# ── decisions ─────────────────────────────────────────────────────────────────

def test_an_error_is_never_an_unrecorded_allow():
    d = error(Stage.INPUT, Reason.GUARD_FAILURE)
    assert d.action is Action.ERROR
    assert d.effective is Action.REJECT          # fail closed by default
    assert d.blocks and not d.allowed


def test_an_advisory_error_can_be_enforced_as_allow_but_stays_an_error_in_the_record():
    d = error(Stage.INPUT, Reason.CLASSIFIER_UNAVAILABLE, enforced_as=Action.ALLOW)
    assert d.action is Action.ERROR              # what is stored and counted
    assert d.effective is Action.ALLOW           # what the pipeline does
    assert d.allowed


@pytest.mark.parametrize("make,blocks", [
    (lambda: allow(Stage.INPUT), False),
    (lambda: redacted(Stage.OUTPUT, Reason.PII_REDACTED), False),
    (lambda: reject(Stage.INPUT, Reason.QUERY_TOO_LONG), True),
    (lambda: abstain(Stage.CONTEXT, Reason.CONTEXT_EMPTY), True),
    (lambda: GuardrailDecision(Action.REQUIRE_APPROVAL, Stage.TOOL, Reason.TOOL_NEEDS_APPROVAL), True),
])
def test_only_allow_and_redaction_proceed(make, blocks):
    assert make().blocks is blocks


def test_strictest_picks_the_most_restrictive_and_counts_errors_at_their_enforced_severity():
    ok, red, rej = allow(Stage.INPUT), redacted(Stage.OUTPUT, Reason.PII_REDACTED), reject(Stage.INPUT, Reason.QUERY_TOO_LONG)
    assert strictest([ok, red]).action is Action.ALLOW_WITH_REDACTION
    assert strictest([ok, red, rej]).action is Action.REJECT
    assert strictest([ok, error(Stage.INPUT, Reason.GUARD_FAILURE)]).action is Action.ERROR
    assert strictest([red, error(Stage.INPUT, Reason.CLASSIFIER_UNAVAILABLE, enforced_as=Action.ALLOW)]).action is Action.ALLOW_WITH_REDACTION


def test_decision_serialises_without_content():
    d = reject(Stage.INPUT, Reason.QUERY_TOO_LONG, policy_version="1.0-x", length=9000, limit=8000)
    data = d.as_dict()
    assert data["reason"] == "query_too_long" and data["details"] == {"length": 9000, "limit": 8000}


# ── policy: defaults and validation ───────────────────────────────────────────

def test_security_controls_default_to_on():
    p = GuardrailPolicy()
    assert p.enabled and p.redact_secrets and p.recheck_chunk_authorization
    assert p.strip_unsafe_markup and p.block_external_images and p.redact_pii and p.detect_prompt_leak
    assert p.chunk_injection_action == "quarantine"


def test_environment_layer_reads_settings():
    p = policy_from_settings(Settings(guardrail_max_query_tokens=500, guardrail_injection_action="reject"))
    assert p.max_query_tokens == 500 and p.injection_action == "reject"


def test_an_invalid_environment_value_falls_back_to_the_safe_default_not_to_off():
    p = policy_from_settings(Settings(guardrail_injection_action="banana", guardrail_max_query_tokens=-5))
    assert p.injection_action == "flag" and p.max_query_tokens == 2000


@pytest.mark.parametrize("bad", [
    {"max_query_chars": "lots"}, {"max_query_chars": 10}, {"max_query_chars": 10**9},
    {"injection_action": "yolo"}, {"stream_policy": "sometimes"}, {"redact_pii": "yes"},
    {"injection_flag_score": 5.0}, {"nope": 1},
])
def test_invalid_overrides_are_refused_with_a_reason(bad):
    with pytest.raises(PolicyError):
        validate_overrides(bad, tenant=False)


@pytest.mark.parametrize("locked", ["enabled", "redact_secrets", "recheck_chunk_authorization", "version"])
def test_locked_controls_cannot_be_overridden_by_anyone(locked):
    for tenant in (True, False):
        with pytest.raises(PolicyError, match="locked"):
            validate_overrides({locked: False}, tenant=tenant)


def test_tenant_keys_are_a_subset_of_platform_keys_and_exclude_locked_ones():
    assert set(TENANT_TUNABLE) <= set(PLATFORM_TUNABLE)
    for key in ("enabled", "redact_secrets", "recheck_chunk_authorization", "semantic_classifier_enabled", "guard_timeout_seconds"):
        assert key not in TENANT_TUNABLE


def test_a_tenant_cannot_set_a_platform_only_key():
    with pytest.raises(PolicyError, match="platform administrator"):
        validate_overrides({"guard_timeout_seconds": 5.0}, tenant=True)


# ── policy: layering and tighten-only ─────────────────────────────────────────

SETTINGS = Settings()


def test_tenant_can_tighten():
    p = resolve_policy(SETTINGS, tenant_overrides={"max_query_chars": 1000, "injection_action": "reject", "redact_pii": True})
    assert p.max_query_chars == 1000 and p.injection_action == "reject"


def test_a_tenant_value_that_loosens_is_ignored_at_resolution():
    # Even a hand-edited row cannot weaken the platform setting.
    platform = {"max_query_chars": 2000, "chunk_injection_action": "quarantine"}
    p = resolve_policy(SETTINGS, platform_overrides=platform,
                       tenant_overrides={"max_query_chars": 8000, "chunk_injection_action": "flag", "redact_pii": False})
    assert p.max_query_chars == 2000 and p.chunk_injection_action == "quarantine" and p.redact_pii is True


def test_platform_overrides_apply_and_can_loosen_within_range():
    p = resolve_policy(SETTINGS, platform_overrides={"max_query_chars": 3000, "stream_policy": "buffered"})
    assert p.max_query_chars == 3000 and p.stream_policy == "buffered"


def test_an_invalid_stored_override_is_skipped_not_half_applied():
    p = resolve_policy(SETTINGS, platform_overrides={"max_query_chars": "banana", "max_context_chunks": 10})
    assert p.max_query_chars == 8000 and p.max_context_chunks == 10


def test_locked_controls_in_a_stored_row_are_ignored():
    p = resolve_policy(SETTINGS, platform_overrides={"redact_secrets": False, "enabled": False})
    assert p.redact_secrets is True and p.enabled is True


def test_the_master_switch_comes_only_from_the_environment():
    assert resolve_policy(Settings(guardrails_enabled=False)).enabled is False
    assert resolve_policy(Settings(guardrails_enabled=False), platform_overrides={"enabled": True}).enabled is False


def test_reject_threshold_cannot_sit_below_the_flag_threshold():
    p = resolve_policy(SETTINGS, platform_overrides={"injection_flag_score": 0.9, "injection_reject_score": 0.5})
    assert p.injection_reject_score >= p.injection_flag_score


def test_version_identifies_exactly_what_was_enforced():
    a = resolve_policy(SETTINGS)
    b = resolve_policy(SETTINGS)
    c = resolve_policy(SETTINGS, tenant_overrides={"max_query_chars": 1000}, override_revision=3)
    assert a.version == b.version
    assert c.version != a.version and ".3-" in c.version
