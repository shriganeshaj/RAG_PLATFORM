"""
Server-side sessions: revocable logins with rotating refresh tokens.

Why this exists on top of a signed JWT: a stateless token cannot be taken back.
Here the access token (short-lived) names a session row (`sid`), and is honoured
only while that row is live, so logout, disabling an account, a password change
or detected token theft end access immediately instead of at token expiry.

Refresh tokens are single-use and rotate. Presenting one a second time after the
grace window means two parties hold the same token, which is how a stolen one is
detected: the whole session is revoked and both parties must sign in again.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.auth.models import AuthSession, RefreshToken, User, utcnow
from app.auth.security import (
    create_access_token, hash_token, new_refresh_token, new_session_id,
)
from app.core.config import get_settings
from app.core.logger import get_logger

logger = get_logger(__name__)


class SessionError(Exception):
    """A session could not be created, refreshed or validated (always 401)."""


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    """SQLite hands timezone-aware columns back naive; everything stored here is
    UTC, so reattach it before comparing."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


@dataclass
class IssuedSession:
    session_id: str
    access_token: str
    refresh_token: str
    expires_in_seconds: int


class SessionService:
    def __init__(self, settings=None):
        self.settings = settings or get_settings()

    # -- issuing -------------------------------------------------------------

    def _access_token(self, user_id: str, session_id: str) -> str:
        s = self.settings
        return create_access_token(
            user_id, s.jwt_secret, s.jwt_algorithm, s.jwt_expire_minutes,
            extra_claims={"sid": session_id},
        )

    def _new_refresh(self, db: Session, session_id: str, session_expires: datetime, now: datetime) -> str:
        token = new_refresh_token()
        expires = min(now + timedelta(days=self.settings.refresh_token_expire_days), session_expires)
        db.add(RefreshToken(
            session_id=session_id, token_hash=hash_token(token), created_at=now, expires_at=expires,
        ))
        return token

    def create(self, db: Session, user: User, ip: str = "", user_agent: str = "") -> IssuedSession:
        now = utcnow()
        session = AuthSession(
            id=new_session_id(), user_id=user.user_id, created_at=now, last_used_at=now,
            expires_at=now + timedelta(days=self.settings.session_max_days),
            user_agent=(user_agent or "")[:200], ip=(ip or "")[:64],
        )
        db.add(session)
        refresh = self._new_refresh(db, session.id, session.expires_at, now)
        db.commit()
        return IssuedSession(
            session_id=session.id,
            access_token=self._access_token(user.user_id, session.id),
            refresh_token=refresh,
            expires_in_seconds=self.settings.jwt_expire_minutes * 60,
        )

    # -- refreshing ----------------------------------------------------------

    def refresh(self, db: Session, presented: str) -> tuple[User, IssuedSession]:
        """Exchange a refresh token for a new access + refresh pair.

        Raises SessionError for anything that is not a live, unused token of an
        active user; the caller turns that into one generic 401.
        """
        if not presented:
            raise SessionError("missing")
        now = utcnow()
        row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_token(presented)))
        if row is None:
            raise SessionError("unknown token")
        session = db.get(AuthSession, row.session_id)
        if session is None or session.revoked_at is not None:
            raise SessionError("session revoked")
        if _aware(session.expires_at) <= now or _aware(row.expires_at) <= now:
            raise SessionError("expired")

        user = db.scalar(select(User).where(User.user_id == session.user_id))
        if user is None or not user.is_active:
            self.revoke(db, session.id, "user_inactive")
            raise SessionError("user inactive")

        if row.used_at is not None:
            grace = timedelta(seconds=self.settings.refresh_reuse_grace_seconds)
            if now - _aware(row.used_at) > grace:
                # Second use outside the race window: someone else has this token.
                self.revoke(db, session.id, "refresh_reuse")
                logger.warning("Refresh token reuse detected; session %s revoked (user %s).", session.id, user.user_id)
                raise SessionError("reuse")
        else:
            # Atomic claim, so two simultaneous refreshes cannot both "win" the
            # unused token; the loser falls into the grace path below.
            claimed = db.execute(
                update(RefreshToken)
                .where(RefreshToken.id == row.id, RefreshToken.used_at.is_(None))
                .values(used_at=now)
            ).rowcount
            if claimed == 0:
                row = db.get(RefreshToken, row.id)

        session.last_used_at = now
        refresh = self._new_refresh(db, session.id, _aware(session.expires_at), now)
        db.commit()
        return user, IssuedSession(
            session_id=session.id,
            access_token=self._access_token(user.user_id, session.id),
            refresh_token=refresh,
            expires_in_seconds=self.settings.jwt_expire_minutes * 60,
        )

    # -- validating ----------------------------------------------------------

    @staticmethod
    def is_live(db: Session, session_id: str, user_id: str) -> bool:
        """Whether an access token's session is still valid for this user."""
        if not session_id:
            return False
        session = db.get(AuthSession, session_id)
        if session is None or session.user_id != user_id or session.revoked_at is not None:
            return False
        return _aware(session.expires_at) > utcnow()

    # -- revoking ------------------------------------------------------------

    @staticmethod
    def revoke(db: Session, session_id: str, reason: str = "logout") -> None:
        db.execute(
            update(AuthSession)
            .where(AuthSession.id == session_id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=utcnow(), revoked_reason=reason[:32])
        )
        db.commit()

    @staticmethod
    def revoke_all_for_user(
        db: Session, user_id: str, reason: str = "revoked", except_session: Optional[str] = None,
    ) -> int:
        stmt = (
            update(AuthSession)
            .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=utcnow(), revoked_reason=reason[:32])
        )
        if except_session:
            stmt = stmt.where(AuthSession.id != except_session)
        count = db.execute(stmt).rowcount
        db.commit()
        return int(count or 0)

    @staticmethod
    def session_for_refresh(db: Session, presented: str) -> Optional[str]:
        """Session id behind a refresh token, for logout when the access token
        has already expired. No validity checks: it only locates the row to end."""
        if not presented:
            return None
        row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_token(presented)))
        return row.session_id if row else None

    @staticmethod
    def purge(db: Session, keep_revoked_days: int = 7) -> int:
        """Drop sessions long dead, and their refresh tokens. Housekeeping only;
        correctness never depends on it running."""
        cutoff = utcnow() - timedelta(days=keep_revoked_days)
        dead = select(AuthSession.id).where(
            (AuthSession.expires_at < cutoff) | (AuthSession.revoked_at < cutoff)
        )
        db.execute(delete(RefreshToken).where(RefreshToken.session_id.in_(dead)))
        count = db.execute(
            delete(AuthSession).where((AuthSession.expires_at < cutoff) | (AuthSession.revoked_at < cutoff))
        ).rowcount
        db.commit()
        return int(count or 0)


_service: Optional[SessionService] = None


def get_session_service() -> SessionService:
    global _service
    if _service is None:
        _service = SessionService()
    return _service
