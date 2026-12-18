"""The guardrail policy: typed, validated, versioned, and layered.

    built-in safe defaults  <-  environment (Settings)  <-  platform overrides  <-  tenant overrides

Two rules keep this from becoming a way to switch security off:

  * LOCKED controls (the master switch, secret redaction, the authorization re-check on every
    retrieved chunk) are read from the environment only. There is no API that changes them.
  * TENANT overrides may only TIGHTEN a setting, never loosen it, and only for the keys in
    TENANT_TUNABLE. A tenant value that would loosen the platform setting is ignored when the
    policy is resolved (it cannot have been written through the API, but a hand-edited row is
    handled the same way), and the rejection is logged.

A policy that fails validation is never half-applied: writes are refused with the reason, and a
stored override that is invalid at load time is skipped, which leaves the safer layer in force.

`version` identifies exactly what was enforced ("<revision>.<override-revision>-<hash>"). It is
stamped on every guardrail decision, so "which rules blocked this?" has an answer after the
policy has changed.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, fields, replace
from typing import Any, Optional

from app.core.logger import get_logger

logger = get_logger(__name__)

INJECTION_ACTIONS = ("flag", "reject")                 # ordered: later is stricter
CHUNK_ACTIONS = ("flag", "quarantine")
CLASSIFIER_FAILURE = ("flag", "reject")
STREAM_POLICIES = ("provisional", "buffered")


class PolicyError(ValueError):
    """An override that is malformed, out of range, not tunable, or would loosen a control."""


@dataclass(frozen=True)
class GuardrailPolicy:
    # ── identity ────────────────────────────────────────────────────────────
    version: str = "1.0-default"
    # ── locked: environment only ────────────────────────────────────────────
    enabled: bool = True
    redact_secrets: bool = True
    recheck_chunk_authorization: bool = True
    # ── input ───────────────────────────────────────────────────────────────
    max_query_chars: int = 8000
    max_query_tokens: int = 2000
    injection_action: str = "flag"
    injection_flag_score: float = 0.45
    injection_reject_score: float = 0.85
    semantic_classifier_enabled: bool = False
    semantic_timeout_seconds: float = 3.0
    classifier_failure: str = "flag"
    # ── context ─────────────────────────────────────────────────────────────
    chunk_injection_action: str = "quarantine"
    chunk_quarantine_score: float = 0.8
    max_context_chunks: int = 40
    stale_after_days: int = 0
    # ── output ──────────────────────────────────────────────────────────────
    redact_pii: bool = True
    block_external_images: bool = True
    strip_unsafe_markup: bool = True
    detect_prompt_leak: bool = True
    max_answer_chars: int = 60000
    stream_policy: str = "provisional"
    # ── reliability ─────────────────────────────────────────────────────────
    guard_timeout_seconds: float = 2.0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# Keys a platform super-admin may set at runtime (everything except the locked controls).
PLATFORM_TUNABLE: dict[str, tuple] = {
    # key: (type, minimum, maximum) or (str, allowed values)
    "max_query_chars": (int, 200, 8000),
    "max_query_tokens": (int, 50, 8000),
    "injection_action": (str, INJECTION_ACTIONS),
    "injection_flag_score": (float, 0.05, 1.0),
    "injection_reject_score": (float, 0.3, 1.0),
    "semantic_classifier_enabled": (bool,),
    "semantic_timeout_seconds": (float, 0.2, 30.0),
    "classifier_failure": (str, CLASSIFIER_FAILURE),
    "chunk_injection_action": (str, CHUNK_ACTIONS),
    "chunk_quarantine_score": (float, 0.3, 1.0),
    "max_context_chunks": (int, 1, 200),
    "stale_after_days": (int, 0, 36500),
    "redact_pii": (bool,),
    "block_external_images": (bool,),
    "strip_unsafe_markup": (bool,),
    "detect_prompt_leak": (bool,),
    "max_answer_chars": (int, 500, 200000),
    "stream_policy": (str, STREAM_POLICIES),
    "guard_timeout_seconds": (float, 0.1, 30.0),
}

# What a tenant administrator may touch, and in which direction "stricter" lies.
#   "lower"  -> a smaller number is stricter           "higher" -> a larger number is stricter
#   "on"     -> True is stricter                       a tuple  -> later entry is stricter
TENANT_TUNABLE: dict[str, Any] = {
    "max_query_chars": "lower",
    "max_query_tokens": "lower",
    "injection_action": INJECTION_ACTIONS,
    "injection_flag_score": "lower",        # a lower threshold flags more
    "injection_reject_score": "lower",
    "chunk_injection_action": CHUNK_ACTIONS,
    "chunk_quarantine_score": "lower",
    "max_context_chunks": "lower",
    "redact_pii": "on",
    "block_external_images": "on",
    "strip_unsafe_markup": "on",
    "detect_prompt_leak": "on",
    "max_answer_chars": "lower",
    "stream_policy": ("provisional", "buffered"),
}

_LOCKED = frozenset({"enabled", "redact_secrets", "recheck_chunk_authorization", "version"})


def _coerce(key: str, value: Any) -> Any:
    spec = PLATFORM_TUNABLE.get(key)
    if spec is None:
        raise PolicyError(f"'{key}' is not a tunable guardrail setting.")
    kind = spec[0]
    try:
        if kind is bool:
            if not isinstance(value, bool):
                raise PolicyError(f"'{key}' must be true or false.")
            return value
        if kind is int:
            if isinstance(value, bool) or int(value) != value:
                raise PolicyError(f"'{key}' must be a whole number.")
            value = int(value)
        elif kind is float:
            if isinstance(value, bool):
                raise PolicyError(f"'{key}' must be a number.")
            value = float(value)
        elif kind is str:
            value = str(value)
    except (TypeError, ValueError) as exc:
        raise PolicyError(f"'{key}' has an invalid value.") from exc
    if kind is str:
        if value not in spec[1]:
            raise PolicyError(f"'{key}' must be one of: {', '.join(spec[1])}.")
        return value
    low, high = spec[1], spec[2]
    if not (low <= value <= high):
        raise PolicyError(f"'{key}' must be between {low} and {high}.")
    return value


def validate_overrides(overrides: dict[str, Any], *, tenant: bool) -> dict[str, Any]:
    """Coerced overrides, or PolicyError naming the first problem. `tenant=True` additionally
    restricts the keys to TENANT_TUNABLE."""
    if not isinstance(overrides, dict):
        raise PolicyError("Overrides must be an object of setting -> value.")
    clean: dict[str, Any] = {}
    for key, value in overrides.items():
        if key in _LOCKED:
            raise PolicyError(f"'{key}' is a locked control and cannot be changed through the API.")
        if tenant and key in PLATFORM_TUNABLE and key not in TENANT_TUNABLE:
            raise PolicyError(f"'{key}' may only be changed by the platform administrator.")
        clean[key] = _coerce(key, value)
    return clean


def _is_stricter_or_equal(key: str, new: Any, base: Any) -> bool:
    rule = TENANT_TUNABLE.get(key)
    if rule == "lower":
        return new <= base
    if rule == "higher":
        return new >= base
    if rule == "on":
        return bool(new) or not bool(base)
    if isinstance(rule, tuple):
        return rule.index(new) >= rule.index(base)
    return False


def _apply(base: GuardrailPolicy, overrides: dict[str, Any], *, tenant: bool, label: str) -> GuardrailPolicy:
    applied: dict[str, Any] = {}
    for key, value in (overrides or {}).items():
        try:
            clean = validate_overrides({key: value}, tenant=tenant)[key]
        except PolicyError as exc:
            logger.warning("Ignoring %s guardrail override %s: %s", label, key, exc)
            continue
        if tenant and not _is_stricter_or_equal(key, clean, getattr(base, key)):
            logger.warning("Ignoring %s guardrail override %s: it would loosen the platform setting.", label, key)
            continue
        applied[key] = clean
    return replace(base, **applied) if applied else base


def _clamp_pair(policy: GuardrailPolicy) -> GuardrailPolicy:
    """A reject threshold below the flag threshold would make 'flag' unreachable; keep order."""
    if policy.injection_reject_score < policy.injection_flag_score:
        return replace(policy, injection_reject_score=policy.injection_flag_score)
    return policy


def policy_from_settings(settings) -> GuardrailPolicy:
    """The environment layer. Reads with getattr defaults because tests and scripts pass
    partial settings objects."""
    g = lambda name, default: getattr(settings, name, default)  # noqa: E731
    base = GuardrailPolicy(
        enabled=bool(g("guardrails_enabled", True)),
        max_query_chars=int(g("max_query_chars", 8000)),
        max_query_tokens=int(g("guardrail_max_query_tokens", 2000)),
        injection_action=g("guardrail_injection_action", "flag"),
        injection_flag_score=float(g("guardrail_injection_flag_score", 0.45)),
        injection_reject_score=float(g("guardrail_injection_reject_score", 0.85)),
        semantic_classifier_enabled=bool(g("guardrail_semantic_classifier_enabled", False)),
        semantic_timeout_seconds=float(g("guardrail_semantic_timeout_seconds", 3.0)),
        classifier_failure=g("guardrail_classifier_failure", "flag"),
        chunk_injection_action=g("guardrail_chunk_injection_action", "quarantine"),
        chunk_quarantine_score=float(g("guardrail_chunk_quarantine_score", 0.8)),
        max_context_chunks=int(g("guardrail_max_context_chunks", 40)),
        stale_after_days=int(g("guardrail_stale_after_days", 0)),
        redact_pii=bool(g("guardrail_redact_pii", True)),
        block_external_images=bool(g("guardrail_block_external_images", True)),
        max_answer_chars=int(g("guardrail_max_answer_chars", 60000)),
        stream_policy=g("guardrail_stream_policy", "provisional"),
        guard_timeout_seconds=float(g("guardrail_timeout_seconds", 2.0)),
    )
    try:
        # Validate the environment layer with the same rules as an override; a bad value
        # falls back to the built-in default for that key, loudly.
        env_values = {k: v for k, v in base.as_dict().items() if k in PLATFORM_TUNABLE}
        good = {}
        for key, value in env_values.items():
            try:
                good[key] = _coerce(key, value)
            except PolicyError as exc:
                logger.error("Invalid guardrail setting in the environment (%s); using the built-in default.", exc)
        base = replace(GuardrailPolicy(enabled=base.enabled), **good)
    except Exception:  # noqa: BLE001
        logger.exception("Guardrail settings could not be validated; using built-in defaults.")
        base = GuardrailPolicy(enabled=base.enabled)
    return _clamp_pair(base)


def _digest(policy: GuardrailPolicy) -> str:
    payload = {k: v for k, v in policy.as_dict().items() if k != "version"}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:8]


def resolve_policy(
    settings, *, platform_overrides: Optional[dict[str, Any]] = None,
    tenant_overrides: Optional[dict[str, Any]] = None, override_revision: int = 0,
) -> GuardrailPolicy:
    """The policy in force for one tenant."""
    base = policy_from_settings(settings)
    base = _apply(base, platform_overrides or {}, tenant=False, label="platform")
    base = _apply(base, tenant_overrides or {}, tenant=True, label="tenant")
    base = _clamp_pair(base)
    revision = str(getattr(settings, "guardrail_policy_revision", "1"))
    return replace(base, version=f"{revision}.{override_revision}-{_digest(base)}")


def policy_fields() -> list[str]:
    return [f.name for f in fields(GuardrailPolicy)]
