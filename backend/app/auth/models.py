"""
User model.

Deliberately minimal: this platform had no authentication at all, and the
telemetry layer needs exactly one thing from auth — a stable user identity to
attribute requests to. Anything beyond that (org/tenant, roles beyond admin,
password reset, email verification, SSO) is a product decision, not something to
invent here.

Lives in the same database as the telemetry tables because every user metric
(DAU/WAU/MAU, per-user drill-down, top users) is a join between the two, and a
cross-database join cannot be expressed in SQL.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.auth.rbac import DEFAULT_TENANT_ID, Role
from app.db.sql import Base


def utcnow() -> datetime:
    """Timezone-aware UTC now.

    Every timestamp in the telemetry schema is stored in UTC. Analytics windows
    ("today", "last 7 days") are meaningless if rows are written in mixed local
    times, and SQLite has no timezone type to catch the mistake for us.
    """
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Public, non-guessable identifier used everywhere outside this table —
    # telemetry rows, API paths, dashboard URLs. Keeps the autoincrement primary
    # key from leaking user counts or ordering.
    user_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    # bcrypt hash. Never the password, never a reversible transform of it.
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    is_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # ── Tenancy / RBAC ───────────────────────────────────────────────────
    # `is_admin` above predates roles and stays authoritative for the analytics
    # gate it was built for; `role` is the finer-grained tenant-wide role
    # (app/auth/rbac.py) that document and knowledge-base authorization reads.
    # An is_admin user is treated as Role.ADMIN regardless of this column, so
    # the two can never disagree in the dangerous direction.
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default=DEFAULT_TENANT_ID, server_default=DEFAULT_TENANT_ID,
        index=True,
    )
    role: Mapped[str] = mapped_column(
        String(32), nullable=False, default=Role.USER.value, server_default=Role.USER.value,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )
    # Maintained by the telemetry writer on meaningful activity, so "last active"
    # reflects real use rather than the last time a page was opened.
    last_active_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )

    __table_args__ = (
        # "How many new users joined in this window" — acceptance criterion 5.
        Index("ix_users_created_at_id", "created_at", "id"),
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<User {self.user_id} {self.email!r} admin={self.is_admin}>"


class AuthSession(Base):
    """One login. An access token carries its id (`sid`) and is honoured only while
    this row is live, which is what makes logout, account disable and password
    change revoke a token that has not yet expired."""

    __tablename__ = "auth_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    # Absolute end of the login, however often it is refreshed.
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    user_agent: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    ip: Mapped[str] = mapped_column(String(64), nullable=False, default="")


class RefreshToken(Base):
    """A single-use refresh token. Only its SHA-256 is stored, so a database
    leak does not hand out working sessions."""

    __tablename__ = "auth_refresh_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LoginAttempt(Base):
    """A failed login (or a registration) used for brute-force throttling. The
    key is a hash, so the table does not become a list of probed email
    addresses."""

    __tablename__ = "auth_login_attempts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    __table_args__ = (Index("ix_auth_login_attempts_lookup", "scope", "key", "created_at"),)
