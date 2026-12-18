"""MCP gate configuration and statistics.

Thresholds are PLATFORM configuration: they change what every tenant's answers are allowed to say. They are
stored durably and versioned (services/mcp/gate_config.py), so a restart keeps them and every worker uses the
same values.

  GET  /api/mcp/thresholds                       platform thresholds in force (admin)
  PUT  /api/mcp/thresholds                       change them (super admin ACCOUNT, never the machine token)
  GET  /api/mcp/thresholds/effective             what applies to a tenant, and which versions produced it
  GET  /api/mcp/thresholds/tenants/{tenant}      a tenant's own override (that tenant's admin, or a super admin)
  PUT  /api/mcp/thresholds/tenants/{tenant}      tighten for one tenant (same people); never loosens the platform value
  GET  /api/mcp/thresholds/versions               every version of a scope: who, what, when, why
  GET  /api/mcp/stats                            allowed / blocked counters (this worker's process)

Every write is validated (range, the environment-only faithfulness floor, tighten-only for tenants), is
atomic, optionally guarded by `expected_version`, and lands in the tamper-evident audit log with before and
after.
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app import audit
from app.api.deps import get_mcp_service_dep
from app.auth.authorization import Identity
from app.auth.deps import require_admin, require_ops_access, require_super_admin_user, tenant_scope
from app.auth.models import User
from app.auth.rbac import is_admin_role
from app.core.logger import get_logger
from app.models.schemas import MCPThresholds
from app.services.mcp import gate_config
from app.services.mcp.mcp_service import MCPService

router = APIRouter(prefix="/api/mcp", tags=["mcp"])
logger = get_logger(__name__)


def _tenant_admin(identity: Identity = Depends(require_ops_access)) -> Identity:
    """An administrator who is a person: a threshold change must be attributable."""
    if identity.user_id is None:
        raise HTTPException(status_code=403, detail="A signed-in administrator is required.")
    if not is_admin_role(identity.role):
        raise HTTPException(status_code=403, detail="Administrator access required.")
    return identity


def _check_tenant(identity: Identity, tenant_id: str) -> None:
    if not tenant_id or tenant_id.strip().lower() in ("global", "platform"):
        raise HTTPException(status_code=422, detail="That is not a valid tenant id.")
    confined = tenant_scope(identity)
    if confined is not None and confined != tenant_id:
        raise HTTPException(status_code=403, detail="You can only change your own organisation's thresholds.")


def _save(scope: str, payload: MCPThresholds, actor_id: str, reason: str, expected_version: Optional[int]):
    try:
        return gate_config.save(scope, payload, updated_by=actor_id, reason=reason, expected_version=expected_version)
    except gate_config.GateConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except gate_config.GateConfigConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/thresholds", response_model=MCPThresholds)
def get_thresholds(
    mcp: MCPService = Depends(get_mcp_service_dep), _admin=Depends(require_admin),
) -> MCPThresholds:
    return mcp.get_thresholds()


@router.put("/thresholds", response_model=MCPThresholds)
def update_thresholds(
    payload: MCPThresholds,
    request: Request,
    expected_version: Optional[int] = Query(default=None, ge=0, description="fail with 409 unless the active version is this"),
    reason: str = Query(default="", max_length=500),
    mcp: MCPService = Depends(get_mcp_service_dep),
    actor: User = Depends(require_super_admin_user),
) -> MCPThresholds:
    before = gate_config.current(gate_config.PLATFORM)
    saved = _save(gate_config.PLATFORM, payload, actor.user_id, reason, expected_version)
    mcp.set_thresholds(payload)                    # keeps a service running without the store in step
    logger.info("MCP thresholds changed by %s: v%s -> v%s", actor.user_id, before.version if before else 0, saved.version)
    # The quality gate decides which answers users see: a change to it is exactly the kind of action that
    # must be attributable, with before and after.
    audit.record(
        "mcp.thresholds.update", actor=actor, request=request, target_type="platform",
        target_id="mcp_thresholds",
        detail={"before": before.as_dict() if before else None, "after": saved.as_dict()},
    )
    return payload


@router.get("/thresholds/effective")
def effective_thresholds(
    tenant_id: Optional[str] = Query(default=None), identity: Identity = Depends(_tenant_admin),
) -> dict:
    confined = tenant_scope(identity)
    if confined is not None:
        tenant_id = confined                        # a tenant administrator sees their own tenant only
    eff = gate_config.effective(tenant_id)
    return {
        "tenant_id": tenant_id, "label": eff.label, "stale": eff.stale,
        "context_precision_min": eff.thresholds.context_precision_min,
        "faithfulness_min": eff.thresholds.faithfulness_min,
        "faithfulness_floor": gate_config.faithfulness_floor(),
    }


@router.get("/thresholds/tenants/{tenant_id}")
def get_tenant_thresholds(tenant_id: str, identity: Identity = Depends(_tenant_admin)) -> dict:
    _check_tenant(identity, tenant_id)
    cur = gate_config.current(gate_config.tenant_scope_name(tenant_id))
    return {"tenant_id": tenant_id, "override": cur.as_dict() if cur else None}


@router.put("/thresholds/tenants/{tenant_id}")
def update_tenant_thresholds(
    tenant_id: str,
    payload: MCPThresholds,
    request: Request,
    expected_version: Optional[int] = Query(default=None, ge=0),
    reason: str = Query(default="", max_length=500),
    identity: Identity = Depends(_tenant_admin),
) -> dict:
    _check_tenant(identity, tenant_id)
    scope = gate_config.tenant_scope_name(tenant_id)
    before = gate_config.current(scope)
    saved = _save(scope, payload, identity.user_id, reason, expected_version)
    audit.record(
        "mcp.thresholds.tenant_update", actor=identity, request=request, tenant_id=tenant_id,
        target_type="mcp_thresholds", target_id=scope,
        detail={"before": before.as_dict() if before else None, "after": saved.as_dict()},
    )
    return {"tenant_id": tenant_id, "override": saved.as_dict()}


@router.get("/thresholds/versions")
def threshold_versions(
    tenant_id: Optional[str] = Query(default=None), limit: int = Query(default=50, ge=1, le=500),
    identity: Identity = Depends(_tenant_admin),
) -> dict:
    confined = tenant_scope(identity)
    if tenant_id is None:
        if confined is not None:
            raise HTTPException(status_code=403, detail="The platform history is for platform administrators.")
        scope = gate_config.PLATFORM
    else:
        _check_tenant(identity, tenant_id)
        scope = gate_config.tenant_scope_name(tenant_id)
    return {"scope": scope, "versions": gate_config.history(scope, limit)}


@router.get("/stats")
def get_stats(
    mcp: MCPService = Depends(get_mcp_service_dep), _admin=Depends(require_admin),
) -> dict:
    allowed, blocked = mcp.aggregate_counts()
    total = allowed + blocked
    return {
        "allowed": allowed,
        "blocked": blocked,
        "total": total,
        "block_rate": round(blocked / total, 4) if total else 0.0,
        "scope": "this worker process",
    }
