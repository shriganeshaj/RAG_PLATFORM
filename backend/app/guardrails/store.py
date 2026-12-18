"""Where guardrail decisions and policy overrides are kept.

Two tables, both on the application's SQL database (the same one as users, sessions and the
audit log), created by `init_db`:

  guardrail_events           one row per NON-allow decision (a refusal, an abstention, a redaction,
                             a flagged injection attempt, a guard failure). Content-free by
                             construction: reason codes, scores, counts and identifiers. Never a
                             prompt, an answer, a document passage or a secret. A reviewer can mark a
                             row a true or false positive; that is the data the false-positive rate
                             is computed from.
  guardrail_policy_overrides one row per scope ("global" or a tenant id): the validated override
                             object, a revision that increases on every change, and who made it.

Every write commits explicitly (session_scope() is a plain Session, not a committing context). Writes never raise into a request: a failed write is logged and the request carries on, because
the DECISION was already enforced in memory. (The audit log of policy changes is separate and
tamper-evident; see app/audit.)
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import DateTime, Float, Index, Integer, String, Text, delete, func, select, update
from sqlalchemy.orm import Mapped, mapped_column

from app.auth.models import utcnow
from app.core.logger import get_logger
from app.db.sql import Base, session_scope

logger = get_logger(__name__)

_ID = String(64)
MAX_DETAIL_BYTES = 1500


class GuardrailEvent(Base):
    __tablename__ = "guardrail_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    tenant_id: Mapped[str] = mapped_column(_ID, nullable=False, default="")
    user_id: Mapped[str] = mapped_column(_ID, nullable=False, default="")
    trace_id: Mapped[str] = mapped_column(_ID, nullable=False, default="")
    stage: Mapped[str] = mapped_column(String(24), nullable=False)
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    effective: Mapped[str] = mapped_column(String(24), nullable=False)
    reason: Mapped[str] = mapped_column(String(48), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(48), nullable=False, default="")
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # "" (not reviewed) | "true_positive" | "false_positive"
    review: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    reviewed_by: Mapped[str] = mapped_column(_ID, nullable=False, default="")
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_gr_ts", "ts"),
        Index("ix_gr_tenant_ts", "tenant_id", "ts"),
        Index("ix_gr_reason_ts", "reason", "ts"),
    )


class GuardrailPolicyRow(Base):
    __tablename__ = "guardrail_policy_overrides"

    scope: Mapped[str] = mapped_column(_ID, primary_key=True)          # "global" or a tenant id
    overrides: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_by: Mapped[str] = mapped_column(_ID, nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


REVIEW_VALUES = ("true_positive", "false_positive")


def _bounded(detail: dict) -> str:
    text = json.dumps(detail or {}, default=str, separators=(",", ":"))
    if len(text) > MAX_DETAIL_BYTES:
        text = json.dumps({"truncated": True, "keys": sorted((detail or {}).keys())[:20]})
    return text


# ── events ────────────────────────────────────────────────────────────────────

def record_event(
    decision, *, tenant_id: str = "", user_id: str = "", trace_id: str = "",
) -> Optional[int]:
    """Persist one decision. Returns the row id, or None if it could not be written."""
    try:
        with session_scope() as db:
            row = GuardrailEvent(
                tenant_id=tenant_id or "", user_id=user_id or "", trace_id=trace_id or "",
                stage=decision.stage.value, action=decision.action.value, effective=decision.effective.value,
                reason=decision.reason.value, policy_version=decision.policy_version,
                latency_ms=round(float(decision.latency_ms), 3), detail=_bounded(decision.details),
            )
            db.add(row)
            db.flush()
            event_id = int(row.id)
            db.commit()          # session_scope() does not commit on exit
            return event_id
    except Exception:  # noqa: BLE001
        logger.warning("Could not record guardrail event (%s/%s).", decision.stage.value, decision.reason.value)
        logger.debug("Guardrail event write failure detail", exc_info=True)
        return None


def _scope_filter(stmt, tenant_id: Optional[str]):
    return stmt if tenant_id is None else stmt.where(GuardrailEvent.tenant_id == tenant_id)


def summary(*, tenant_id: Optional[str], days: int = 7) -> dict[str, Any]:
    """Counts for the admin view. `tenant_id=None` means every tenant (platform administrator)."""
    since = utcnow() - timedelta(days=max(1, days))
    with session_scope() as db:
        base = select(GuardrailEvent).where(GuardrailEvent.ts >= since)
        base = _scope_filter(base, tenant_id)
        sub = base.subquery()
        by_action = dict(db.execute(select(sub.c.effective, func.count()).group_by(sub.c.effective)).all())
        by_reason = dict(db.execute(select(sub.c.reason, func.count()).group_by(sub.c.reason)).all())
        by_stage = dict(db.execute(select(sub.c.stage, func.count()).group_by(sub.c.stage)).all())
        reviewed = dict(db.execute(select(sub.c.review, func.count()).where(sub.c.review != "").group_by(sub.c.review)).all())
        latency = db.execute(select(func.avg(sub.c.latency_ms), func.max(sub.c.latency_ms))).one()
        errors = db.execute(select(func.count()).select_from(sub).where(sub.c.action == "ERROR")).scalar() or 0
    fp = reviewed.get("false_positive", 0)
    tp = reviewed.get("true_positive", 0)
    return {
        "window_days": days,
        "by_action": by_action, "by_reason": by_reason, "by_stage": by_stage,
        "reviewed": {"true_positive": tp, "false_positive": fp},
        # Of the decisions a human has looked at, how many were wrong. Not a rate over all traffic.
        "false_positive_rate_reviewed": round(fp / (fp + tp), 4) if (fp + tp) else None,
        "guard_errors": int(errors),
        "avg_latency_ms": round(float(latency[0] or 0), 3), "max_latency_ms": round(float(latency[1] or 0), 3),
    }


def list_events(*, tenant_id: Optional[str], limit: int = 50, offset: int = 0, reason: str = "", review: str = "") -> list[dict]:
    stmt = select(GuardrailEvent).order_by(GuardrailEvent.id.desc()).limit(max(1, min(limit, 200))).offset(max(0, offset))
    stmt = _scope_filter(stmt, tenant_id)
    if reason:
        stmt = stmt.where(GuardrailEvent.reason == reason)
    if review:
        stmt = stmt.where(GuardrailEvent.review == ("" if review == "unreviewed" else review))
    with session_scope() as db:
        rows = db.execute(stmt).scalars().all()
        return [
            {
                "id": r.id, "ts": r.ts.isoformat() if r.ts else None, "tenant_id": r.tenant_id, "trace_id": r.trace_id,
                "stage": r.stage, "action": r.action, "effective": r.effective, "reason": r.reason,
                "policy_version": r.policy_version, "latency_ms": r.latency_ms,
                "detail": _loads(r.detail), "review": r.review,
            }
            for r in rows
        ]


def review_event(event_id: int, verdict: str, *, reviewer: str, tenant_id: Optional[str]) -> bool:
    """Mark an event a true or false positive. `tenant_id` confines a tenant administrator to
    their own tenant's events; the platform administrator passes None."""
    if verdict not in REVIEW_VALUES:
        raise ValueError("verdict must be 'true_positive' or 'false_positive'")
    stmt = update(GuardrailEvent).where(GuardrailEvent.id == event_id)
    if tenant_id is not None:
        stmt = stmt.where(GuardrailEvent.tenant_id == tenant_id)
    stmt = stmt.values(review=verdict, reviewed_by=reviewer, reviewed_at=utcnow())
    with session_scope() as db:
        changed = db.execute(stmt).rowcount > 0
        db.commit()
        return changed


def purge_events_before(cutoff: datetime) -> int:
    with session_scope() as db:
        removed = db.execute(delete(GuardrailEvent).where(GuardrailEvent.ts < cutoff)).rowcount
        db.commit()
        return removed


def _loads(text: str) -> dict:
    try:
        value = json.loads(text or "{}")
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


# ── policy overrides ──────────────────────────────────────────────────────────

def load_overrides(scope: str) -> tuple[dict, int]:
    """(overrides, revision) for one scope; ({}, 0) when none are set."""
    with session_scope() as db:
        row = db.get(GuardrailPolicyRow, scope)
        if row is None:
            return {}, 0
        return _loads(row.overrides), int(row.revision)


def save_overrides(scope: str, overrides: dict, *, updated_by: str) -> int:
    """Replace a scope's overrides (already validated by the caller). Returns the new revision."""
    with session_scope() as db:
        row = db.get(GuardrailPolicyRow, scope)
        if row is None:
            row = GuardrailPolicyRow(scope=scope, overrides=json.dumps(overrides, sort_keys=True), revision=1,
                                     updated_by=updated_by)
            db.add(row)
        else:
            row.overrides = json.dumps(overrides, sort_keys=True)
            row.revision = int(row.revision) + 1
            row.updated_by = updated_by
            row.updated_at = utcnow()
        db.flush()
        revision = int(row.revision)
        db.commit()
        return revision
