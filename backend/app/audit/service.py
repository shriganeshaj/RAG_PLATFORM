"""Writing, reading and verifying the audit log.

`record()` is what the rest of the app calls. It is deliberately hard to misuse:

  * it never raises into the request (a failing audit write must not turn a
    successful action into a 500), but a failure is logged at ERROR with the
    action name, so a broken audit trail is visible rather than silent;
  * it never stores content: callers pass identifiers, and `query_digest()` turns
    a user's question into a short hash + length;
  * it resolves the caller's IP the same way the rate limiter does (forwarding
    headers are honoured only from configured trusted proxies).
"""
from __future__ import annotations

import hashlib
import json
import threading
import weakref
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select, text

from app.audit.models import AuditEvent
from app.core.hardening import client_ip
from app.core.logger import get_logger
from app.db.sql import session_scope
from app.auth.models import utcnow

logger = get_logger(__name__)

MAX_DETAIL_BYTES = 2000
# Serializes chain extension within one process. Across processes the database
# does it (pg_advisory_xact_lock on PostgreSQL; SQLite has one writer at a time).
_chain_lock = threading.Lock()
_ADVISORY_KEY = 7_283_001


def query_digest(query: str) -> dict:
    """A question as the audit log may hold it: enough to correlate and to prove
    "this exact text was asked", with none of the text."""
    return {
        "query_sha": hashlib.sha256((query or "").encode("utf-8")).hexdigest()[:16],
        "query_len": len(query or ""),
    }


def identifier_digest(value: str) -> str:
    """For a failed login the account may not exist, and the typed address may be
    someone else's: keep a stable pseudonym, not the address."""
    return "h:" + hashlib.sha256((value or "").strip().lower().encode("utf-8")).hexdigest()[:16]


def _actor_fields(actor: Any) -> tuple[str, str, str, str]:
    """(type, id, role, tenant) from an Identity, a User row, or None."""
    if actor is None:
        return "anonymous", "", "", ""
    user_id = getattr(actor, "user_id", None) or getattr(actor, "id", None)
    role = getattr(actor, "role", "")
    role = getattr(role, "value", role) or ""
    tenant = getattr(actor, "tenant_id", "") or ""
    if str(user_id or "").startswith("system:"):
        return "system", str(user_id), "system", tenant
    if getattr(actor, "is_machine", False) or str(user_id or "").startswith("machine"):
        return "machine", str(user_id or ""), str(role), tenant
    if not user_id:
        return "anonymous", "", str(role), tenant
    return "user", str(user_id), str(role), tenant


def _canonical(row: dict) -> str:
    return json.dumps(row, sort_keys=True, separators=(",", ":"), default=str)


def _digest(prev_hash: str, row: dict) -> str:
    return hashlib.sha256((prev_hash + "|" + _canonical(row)).encode("utf-8")).hexdigest()


def _canonical_ts(ts) -> str:
    """The timestamp as it will be hashed. The same instant must hash identically
    at write time (timezone-aware) and at verify time (SQLite returns it naive;
    PostgreSQL returns it aware), so it is normalised to naive UTC."""
    if not isinstance(ts, datetime):
        return str(ts)
    if ts.tzinfo is not None:
        ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
    return ts.isoformat()


def _hashable(ev: AuditEvent) -> dict:
    return {
        "ts": _canonical_ts(ev.ts),
        "tenant_id": ev.tenant_id, "actor_type": ev.actor_type, "actor_id": ev.actor_id,
        "actor_role": ev.actor_role, "action": ev.action, "target_type": ev.target_type,
        "target_id": ev.target_id, "outcome": ev.outcome, "ip": ev.ip,
        "request_id": ev.request_id, "detail": ev.detail,
    }


# Weak references, NOT id(): once an engine is garbage-collected Python may reuse
# its id for a brand-new engine (a fresh in-memory database), which would then
# wrongly look as if it already had the table.
_ensured_engines: "weakref.WeakSet" = weakref.WeakSet()


def _ensure_table(session) -> None:
    """Create the audit table the first time this process writes to a database
    that does not have it yet (a fresh deployment, or an app instance whose
    startup hook has not run). Idempotent and cheap: once per engine."""
    bind = session.get_bind()
    if bind in _ensured_engines:
        return
    AuditEvent.__table__.create(bind=bind, checkfirst=True)
    _ensured_engines.add(bind)


def record(
    action: str, *, actor: Any = None, request: Any = None, tenant_id: str = "",
    target_type: str = "", target_id: str = "", outcome: str = "success",
    detail: Optional[dict] = None, ip: str = "",
) -> bool:
    """Append one event. Returns True when it was written. Never raises."""
    try:
        from app.core.config import get_settings

        settings = get_settings()
        if not getattr(settings, "audit_enabled", True):
            return False
        a_type, a_id, a_role, a_tenant = _actor_fields(actor)
        if request is not None and not ip:
            ip = client_ip(request, getattr(settings, "trusted_proxies", ""))
        request_id = ""
        try:
            from app.telemetry.context import get_request_id

            request_id = get_request_id() or ""
        except Exception:  # noqa: BLE001
            pass
        blob = json.dumps(detail or {}, sort_keys=True, default=str)
        if len(blob.encode("utf-8")) > MAX_DETAIL_BYTES:
            blob = json.dumps({"truncated": True}, sort_keys=True)

        with _chain_lock, session_scope() as session:
            _ensure_table(session)
            if session.bind is not None and session.bind.dialect.name == "postgresql":
                session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _ADVISORY_KEY})
            last = session.execute(
                select(AuditEvent.hash).order_by(AuditEvent.id.desc()).limit(1)
            ).scalar_one_or_none() or ""
            ev = AuditEvent(
                ts=utcnow(), tenant_id=tenant_id or a_tenant, actor_type=a_type, actor_id=a_id,
                actor_role=a_role, action=action, target_type=target_type,
                target_id=str(target_id or ""), outcome=outcome, ip=ip or "",
                request_id=request_id, detail=blob, prev_hash=last,
            )
            ev.hash = _digest(last, _hashable(ev))
            session.add(ev)
            session.commit()
        return True
    except Exception:  # noqa: BLE001 - see module docstring
        logger.error("AUDIT WRITE FAILED for action %r; the audit trail has a gap.", action, exc_info=True)
        return False


def verify_chain(limit: Optional[int] = None) -> dict:
    """Walk the log in order and check every link.

    A row whose own hash does not match its contents was edited; a row whose
    `prev_hash` is not the previous row's hash means something between them was
    removed (or inserted). Returns the first break so it can be investigated.

    After a retention purge the oldest surviving row legitimately points at a row
    that no longer exists. That is accepted ONLY if the purge left its own
    `audit.retention` record naming that exact hash: rows deleted without such a
    record are indistinguishable from tampering, and are reported as a break."""
    broken: Optional[dict] = None
    checked = 0
    prev: Optional[str] = None
    anchor = ""
    anchor_recorded = False
    with session_scope() as session:
        stmt = select(AuditEvent).order_by(AuditEvent.id.asc())
        if limit:
            stmt = stmt.limit(limit)
        for ev in session.execute(stmt).scalars():
            checked += 1
            if prev is None:
                anchor = ev.prev_hash          # "" for an unpruned log
                prev = ev.prev_hash
            if ev.prev_hash != prev:
                broken = {"id": ev.id, "reason": "chain link missing: a row before this one was removed or altered"}
                break
            if ev.hash != _digest(ev.prev_hash, _hashable(ev)):
                broken = {"id": ev.id, "reason": "row contents do not match their hash: it was edited"}
                break
            if anchor and ev.action == "audit.retention":
                try:
                    if json.loads(ev.detail or "{}").get("through_hash") == anchor:
                        anchor_recorded = True
                except ValueError:
                    pass
            prev = ev.hash
    if broken is None and anchor and not limit and not anchor_recorded:
        broken = {"id": None, "reason": "the oldest rows were removed without a retention record"}
    return {"ok": broken is None, "checked": checked, "first_break": broken, "pruned_before": bool(anchor)}


def purge_before(cutoff: datetime) -> int:
    """Retention: delete audit events older than `cutoff`.

    Only the OLDEST contiguous run is removed (by id, so the surviving chain stays
    unbroken), and a signed `audit.retention` event records how many rows went and
    the hash of the last one, which is what lets `verify_chain` tell a legitimate
    purge from someone deleting history."""
    from sqlalchemy import delete

    with _chain_lock, session_scope() as session:
        _ensure_table(session)
        last = session.execute(
            select(AuditEvent.id, AuditEvent.hash).where(AuditEvent.ts < cutoff)
            .order_by(AuditEvent.id.desc()).limit(1)
        ).first()
        if last is None:
            return 0
        # Never prune the newest row: it is the chain's head and the next write needs it.
        newest = session.execute(select(AuditEvent.id).order_by(AuditEvent.id.desc()).limit(1)).scalar_one()
        if last.id >= newest:
            return 0
        removed = session.execute(delete(AuditEvent).where(AuditEvent.id <= last.id)).rowcount
        session.commit()
    record(
        "audit.retention", actor=_SYSTEM, target_type="audit", target_id="",
        detail={"pruned": removed, "through_id": last.id, "through_hash": last.hash,
                "older_than": cutoff.isoformat()},
    )
    return removed


from types import SimpleNamespace  # noqa: E402  (kept next to its only user)

_SYSTEM = SimpleNamespace(user_id="system:retention", role="system")


def query_events(
    *, tenant_id: Optional[str] = None, action: Optional[str] = None, actor_id: Optional[str] = None,
    outcome: Optional[str] = None, since: Optional[datetime] = None, until: Optional[datetime] = None,
    before_id: Optional[int] = None, limit: int = 100,
) -> list[dict]:
    """Newest first. `tenant_id=None` means every tenant (platform admins only)."""
    limit = max(1, min(int(limit), 500))
    stmt = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit)
    if tenant_id is not None:
        stmt = stmt.where(AuditEvent.tenant_id == tenant_id)
    if action:
        stmt = stmt.where(AuditEvent.action.like(action.replace("*", "%")))
    if actor_id:
        stmt = stmt.where(AuditEvent.actor_id == actor_id)
    if outcome:
        stmt = stmt.where(AuditEvent.outcome == outcome)
    if since:
        stmt = stmt.where(AuditEvent.ts >= since)
    if until:
        stmt = stmt.where(AuditEvent.ts <= until)
    if before_id:
        stmt = stmt.where(AuditEvent.id < before_id)
    with session_scope() as session:
        rows = session.execute(stmt).scalars().all()
        return [
            {
                "id": r.id, "ts": r.ts.isoformat() if r.ts else None, "tenant_id": r.tenant_id,
                "actor_type": r.actor_type, "actor_id": r.actor_id, "actor_role": r.actor_role,
                "action": r.action, "target_type": r.target_type, "target_id": r.target_id,
                "outcome": r.outcome, "ip": r.ip, "request_id": r.request_id,
                "detail": json.loads(r.detail) if r.detail else {},
            }
            for r in rows
        ]
