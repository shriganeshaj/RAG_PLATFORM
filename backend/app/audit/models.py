"""The audit log table.

Different from the telemetry tables on purpose. Telemetry answers "how is the
product used" and is allowed to lose rows and be deleted on a schedule. The audit
log answers "who did what to which resource, from where, and was it allowed", so:

  * append-only: the application has no update or delete path for it;
  * tamper-evident: every row carries the hash of the row before it, so editing or
    removing an old row breaks every hash after it (see `service.verify_chain`);
  * content-free: it records actions and identifiers, never prompts, answers or
    document text. A chat is recorded as a hash of the query plus its length.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.auth.models import utcnow
from app.db.sql import Base

_ID = String(64)


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    tenant_id: Mapped[str] = mapped_column(_ID, nullable=False, default="")
    # Who. `actor_type` is user | anonymous | system | machine (the admin token).
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False, default="anonymous")
    actor_id: Mapped[str] = mapped_column(_ID, nullable=False, default="")
    actor_role: Mapped[str] = mapped_column(String(32), nullable=False, default="")

    # What: a dotted verb ("auth.login", "document.delete") and the thing acted on.
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    target_id: Mapped[str] = mapped_column(_ID, nullable=False, default="")

    # Whether it happened: success | denied | failure.
    outcome: Mapped[str] = mapped_column(String(16), nullable=False, default="success")

    ip: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    request_id: Mapped[str] = mapped_column(_ID, nullable=False, default="")
    # Small JSON of identifiers and before/after values (e.g. a role change).
    # Never content. Bounded by `service.MAX_DETAIL_BYTES`.
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")

    # Tamper evidence: hash = sha256(prev_hash | canonical fields).
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")

    __table_args__ = (
        Index("ix_audit_ts", "ts"),
        Index("ix_audit_tenant_ts", "tenant_id", "ts"),
        Index("ix_audit_actor_ts", "actor_id", "ts"),
        Index("ix_audit_action_ts", "action", "ts"),
    )
