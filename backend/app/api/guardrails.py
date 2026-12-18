"""Guardrail administration: what policy is in force, what the guardrails have been doing, and
who may change what.

  GET  /api/guardrails/policy                     the policy in force for the caller's tenant (manager+)
  PUT  /api/guardrails/policy/tenants/{tenant}    tighten a tenant's policy (that tenant's admin, or platform admin)
  PUT  /api/guardrails/policy/global              change a platform setting (super admin account only)
  GET  /api/guardrails/summary                    counts by action / reason / stage, latency, review outcomes
  GET  /api/guardrails/events                     recent non-allow decisions (content-free), tenant-scoped
  POST /api/guardrails/events/{id}/review         mark a decision a true or false positive

Rules the code enforces, not just documents:
  * the master switch and the locked controls are not settable here at all (policy.py);
  * a tenant can only TIGHTEN, and only the keys in policy.TENANT_TUNABLE;
  * a write needs an identifiable person (never the machine token) and is recorded in the
    tamper-evident audit log with the keys and values changed;
  * a tenant administrator sees and reviews only their own tenant's events.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app import audit
from app.auth.authorization import Identity
from app.auth.deps import require_ops_access, require_super_admin_user, tenant_scope
from app.auth.models import User
from app.auth.rbac import Role, is_admin_role
from app.core.config import get_settings
from app.guardrails import get_guardrails, store
from app.guardrails.policy import (
    PLATFORM_TUNABLE, TENANT_TUNABLE, PolicyError, _LOCKED, _is_stricter_or_equal, resolve_policy,
    validate_overrides,
)

router = APIRouter(prefix="/api/guardrails", tags=["guardrails"])


class OverridesBody(BaseModel):
    overrides: dict[str, Any] = Field(default_factory=dict)


class ReviewBody(BaseModel):
    verdict: str


def _admin_identity(identity: Identity = Depends(require_ops_access)) -> Identity:
    """An administrator who is a person: writes must be attributable."""
    if identity.user_id is None:
        raise HTTPException(status_code=403, detail="A signed-in administrator is required.")
    if not is_admin_role(identity.role):
        raise HTTPException(status_code=403, detail="Administrator access required.")
    return identity


def _describe(policy) -> dict[str, Any]:
    data = policy.as_dict()
    return {
        "version": policy.version,
        "policy": {k: v for k, v in data.items() if k != "version"},
        "locked": sorted(k for k in _LOCKED if k != "version"),
        "platform_tunable": sorted(PLATFORM_TUNABLE),
        "tenant_tunable": {k: ("stricter-lower" if v == "lower" else "stricter-on" if v == "on" else list(v))
                           for k, v in TENANT_TUNABLE.items()},
    }


@router.get("/policy")
def get_policy(identity: Identity = Depends(require_ops_access)) -> dict[str, Any]:
    guardrails = get_guardrails()
    tenant = identity.tenant_id
    out = _describe(guardrails.policy_for(tenant))
    out["tenant_id"] = tenant
    platform, rev = store.load_overrides("global")
    tenant_overrides, trev = store.load_overrides(tenant) if tenant else ({}, 0)
    out["overrides"] = {"platform": platform, "tenant": tenant_overrides}
    out["revisions"] = {"platform": rev, "tenant": trev}
    out["master_switch"] = bool(getattr(get_settings(), "guardrails_enabled", True))
    return out


@router.put("/policy/tenants/{tenant_id}")
def put_tenant_policy(
    tenant_id: str, body: OverridesBody, request: Request, identity: Identity = Depends(_admin_identity),
) -> dict[str, Any]:
    # "global" is the store's scope key for the PLATFORM policy row. A tenant with that id would
    # share the row, letting a tenant-level write overwrite platform-wide controls.
    if tenant_id.strip().lower() == "global":
        raise HTTPException(status_code=422, detail="'global' is reserved and cannot be used as a tenant id.")
    # A tenant administrator may only touch their own tenant; the platform administrator any.
    if tenant_scope(identity) is not None and identity.tenant_id != tenant_id:
        raise HTTPException(status_code=403, detail="You can only change your own organisation's policy.")
    try:
        clean = validate_overrides(body.overrides, tenant=True)
    except PolicyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # A tenant may only tighten: compare each value with what the platform policy sets.
    platform, platform_rev = store.load_overrides("global")
    base = resolve_policy(get_settings(), platform_overrides=platform, override_revision=platform_rev)
    for key, value in clean.items():
        if not _is_stricter_or_equal(key, value, getattr(base, key)):
            raise HTTPException(
                status_code=422,
                detail=f"'{key}' would loosen the platform setting ({getattr(base, key)!r}); a tenant may only tighten it.",
            )
    before, _ = store.load_overrides(tenant_id)
    revision = store.save_overrides(tenant_id, clean, updated_by=identity.user_id or "")
    get_guardrails().invalidate_policy(tenant_id)
    audit.record(
        "guardrail.policy.update", actor=identity, request=request, tenant_id=tenant_id,
        target_type="guardrail_policy", target_id=tenant_id,
        detail={"scope": "tenant", "before": before, "after": clean, "revision": revision},
    )
    return {"revision": revision, **_describe(get_guardrails().policy_for(tenant_id))}


@router.put("/policy/global")
def put_global_policy(
    body: OverridesBody, request: Request, user: User = Depends(require_super_admin_user),
) -> dict[str, Any]:
    try:
        clean = validate_overrides(body.overrides, tenant=False)
    except PolicyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    identity = Identity.from_user(user)
    before, _ = store.load_overrides("global")
    revision = store.save_overrides("global", clean, updated_by=identity.user_id or "")
    get_guardrails().invalidate_policy()
    audit.record(
        "guardrail.policy.update", actor=identity, request=request, tenant_id=identity.tenant_id,
        target_type="guardrail_policy", target_id="global",
        detail={"scope": "global", "before": before, "after": clean, "revision": revision},
    )
    return {"revision": revision, **_describe(get_guardrails().policy_for(identity.tenant_id))}


def _scope(identity: Identity, tenant: Optional[str]) -> Optional[str]:
    """The tenant to filter by. Only the platform administrator may choose one (or see all)."""
    confined = tenant_scope(identity)
    if confined is not None:
        return confined
    return tenant or None


@router.get("/summary")
def get_summary(
    days: int = Query(default=7, ge=1, le=90), tenant: Optional[str] = None,
    identity: Identity = Depends(require_ops_access),
) -> dict[str, Any]:
    out = store.summary(tenant_id=_scope(identity, tenant), days=days)
    out["guard_latency"] = get_guardrails().latency.snapshot()
    out["note"] = "guard_latency is per process and resets on restart; per-decision latency is in the events."
    return out


@router.get("/events")
def get_events(
    limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
    reason: str = "", review: str = "", tenant: Optional[str] = None,
    identity: Identity = Depends(require_ops_access),
) -> list[dict]:
    return store.list_events(
        tenant_id=_scope(identity, tenant), limit=limit, offset=offset, reason=reason, review=review,
    )


@router.post("/events/{event_id}/review")
def review_event(
    event_id: int, body: ReviewBody, request: Request, identity: Identity = Depends(_admin_identity),
) -> dict[str, Any]:
    try:
        found = store.review_event(
            event_id, body.verdict, reviewer=identity.user_id or "", tenant_id=tenant_scope(identity),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not found:
        # Also what a tenant administrator gets for another tenant's event: no confirmation it exists.
        raise HTTPException(status_code=404, detail="Event not found.")
    audit.record(
        "guardrail.event.review", actor=identity, request=request, tenant_id=identity.tenant_id,
        target_type="guardrail_event", target_id=str(event_id), detail={"verdict": body.verdict},
    )
    return {"id": event_id, "review": body.verdict}
