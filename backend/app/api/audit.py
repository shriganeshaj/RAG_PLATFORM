"""Read access to the audit log.

Read-only by design: there is no route that writes, edits or deletes an audit
event. Administrators see their own tenant's events; only a platform super_admin
(or the machine token) sees every tenant's.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query

from app.audit import query_events, verify_chain
from app.auth.deps import require_admin
from app.auth.models import User
from app.auth.rbac import Role

router = APIRouter(prefix="/api/audit", tags=["audit"])


def _tenant_filter(user: Optional[User]) -> Optional[str]:
    """None means every tenant. The machine token (no user) and a platform
    super_admin span tenants; a tenant admin is confined to their own."""
    if user is None or Role.parse(user.role, Role.USER) == Role.SUPER_ADMIN:
        return None
    return user.tenant_id


@router.get("")
def list_audit_events(
    action: Optional[str] = Query(default=None, description="Exact action, or a prefix with *, e.g. auth.*"),
    actor_id: Optional[str] = None,
    outcome: Optional[str] = Query(default=None, pattern="^(success|denied|failure)$"),
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
    before_id: Optional[int] = Query(default=None, description="Page back: events older than this id."),
    limit: int = Query(default=100, ge=1, le=500),
    user: Optional[User] = Depends(require_admin),
) -> dict:
    events = query_events(
        tenant_id=_tenant_filter(user), action=action, actor_id=actor_id, outcome=outcome,
        since=since, until=until, before_id=before_id, limit=limit,
    )
    return {
        "events": events,
        "next_before_id": events[-1]["id"] if len(events) == limit else None,
    }


@router.get("/verify")
def verify_audit_chain(user: Optional[User] = Depends(require_admin)) -> dict:
    """Check that no audit row has been edited or removed. The chain is global, so
    this walks every tenant's rows but returns only the verdict and the id of the
    first break, never other tenants' data."""
    return verify_chain()
