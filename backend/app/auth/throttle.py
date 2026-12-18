"""
Brute-force protection for login and registration.

State lives in the application database rather than in process memory, so a
restart does not hand an attacker a fresh allowance and several workers share one
count. Failures are tracked on three scopes and the first to reach its limit
locks that scope out:

  pair   (email, ip)  tight   - stops guessing one account from one machine
  email               looser  - stops a botnet guessing one account
  ip                  loosest - stops one machine spraying many accounts

The tight limit is per (email, ip) on purpose: a limit on the email alone would
let anyone lock a known victim out of their own account just by failing logins.
Unknown emails are counted exactly like known ones, so lockout cannot be used to
tell which addresses are registered.
"""
from __future__ import annotations

import hashlib
import math
from datetime import timedelta
from typing import Optional

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.auth.models import LoginAttempt, utcnow
from app.auth.sessions import _aware
from app.core.config import get_settings
from app.core.logger import get_logger

logger = get_logger(__name__)


class Throttled(Exception):
    """Too many attempts. `retry_after` is whole seconds until a retry can work."""

    def __init__(self, retry_after: int):
        super().__init__("Too many attempts.")
        self.retry_after = max(1, int(retry_after))


def _h(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(p.strip().lower() for p in parts).encode("utf-8")).hexdigest()


class LoginThrottle:
    def __init__(self, settings=None):
        self.settings = settings or get_settings()

    def _scopes(self, email: str, ip: str) -> list[tuple[str, str, int]]:
        s = self.settings
        return [
            ("pair", _h(email, ip), s.login_max_failures),
            ("email", _h(email), s.login_max_failures_per_email),
            ("ip", _h(ip), s.login_max_failures_per_ip),
        ]

    def _retry_after(self, db: Session, scope: str, key: str, limit: int, window: int) -> Optional[int]:
        """Seconds until fewer than `limit` failures remain in the window, or None
        when the scope is not locked."""
        now = utcnow()
        since = now - timedelta(seconds=window)
        times = list(db.scalars(
            select(LoginAttempt.created_at)
            .where(LoginAttempt.scope == scope, LoginAttempt.key == key, LoginAttempt.created_at >= since)
            .order_by(LoginAttempt.created_at.desc())
            .limit(limit)
        ))
        if len(times) < limit:
            return None
        # The limit-th most recent failure is the one whose ageing out unlocks.
        unlock = _aware(times[limit - 1]) + timedelta(seconds=window)
        return max(1, math.ceil((unlock - now).total_seconds()))

    def check(self, db: Session, email: str, ip: str) -> None:
        """Raise Throttled if any scope is locked. Run BEFORE the password check,
        so a locked caller learns nothing about whether their guess was right."""
        window = self.settings.login_lockout_window_seconds
        worst = 0
        for scope, key, limit in self._scopes(email, ip):
            wait = self._retry_after(db, scope, key, limit, window)
            if wait:
                worst = max(worst, wait)
        if worst:
            raise Throttled(worst)

    def record_failure(self, db: Session, email: str, ip: str) -> None:
        for scope, key, _limit in self._scopes(email, ip):
            db.add(LoginAttempt(scope=scope, key=key))
        db.commit()

    def clear_success(self, db: Session, email: str, ip: str) -> None:
        """A correct password clears the (email, ip) count only. The shared
        email/ip counts keep ageing out on their own, so an attacker who owns one
        valid account cannot reset the count they use against others."""
        db.execute(delete(LoginAttempt).where(
            LoginAttempt.scope == "pair", LoginAttempt.key == _h(email, ip)
        ))
        db.commit()

    # -- registration --------------------------------------------------------

    def check_register(self, db: Session, ip: str) -> None:
        limit = self.settings.register_max_per_ip_per_hour
        wait = self._retry_after(db, "register", _h(ip), limit, 3600)
        if wait:
            raise Throttled(wait)

    def record_register(self, db: Session, ip: str) -> None:
        db.add(LoginAttempt(scope="register", key=_h(ip)))
        db.commit()

    # -- housekeeping --------------------------------------------------------

    @staticmethod
    def purge(db: Session, older_than_seconds: int = 86400) -> int:
        cutoff = utcnow() - timedelta(seconds=older_than_seconds)
        count = db.execute(delete(LoginAttempt).where(LoginAttempt.created_at < cutoff)).rowcount
        db.commit()
        return int(count or 0)

    @staticmethod
    def count(db: Session, scope: str) -> int:
        return int(db.scalar(select(func.count(LoginAttempt.id)).where(LoginAttempt.scope == scope)) or 0)


_throttle: Optional[LoginThrottle] = None


def get_login_throttle() -> LoginThrottle:
    global _throttle
    if _throttle is None:
        _throttle = LoginThrottle()
    return _throttle
