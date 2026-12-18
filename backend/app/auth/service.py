"""
AuthService — registration, authentication, lookup, and role administration.

Roles live in the database (users.role) and are changed only through
change_role(), which enforces may_manage / may_assign on the server. Nothing a
request carries ever decides a role or a tenant: registration always yields the
configured default (never an administrator), and the first super_admin is
created out-of-band with scripts/provision_admin.py (provision_super_admin).
AUTH_ADMIN_EMAILS is no longer honoured: promoting "whoever registers this email
first" is an account takeover waiting for a fresh database.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.models import User, utcnow
from app.auth.rbac import Role, is_admin_role
from app.auth.security import (
    burn_password_check, hash_password, new_user_id, password_problem, verify_password,
)
from app.auth.sessions import SessionService
from app.core.config import get_settings
from app.core.logger import get_logger

logger = get_logger(__name__)


class AuthError(Exception):
    """Raised for expected auth failures; the API layer maps these to 4xx."""

    def __init__(self, message: str, status_code: int = 400, headers: Optional[dict] = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.headers = headers


class AuthService:
    def __init__(self, settings=None):
        self.settings = settings or get_settings()

    #: Roles a self-service signup may receive. Never an administrator, however
    #: DEFAULT_USER_ROLE is set: a misconfigured default must not turn the public
    #: signup form into an admin-creation form.
    _SELF_SERVICE_ROLES = frozenset({Role.USER, Role.VIEWER})

    def _add_user(
        self, session: Session, email: str, password: str, display_name: str,
        role: Role, tenant_id: str,
    ) -> User:
        problem = password_problem(password, email, getattr(self.settings, "password_min_length", 8))
        if problem:
            raise AuthError(problem, 400)
        user = User(
            user_id=new_user_id(),
            email=email,
            password_hash=hash_password(password, self.settings.bcrypt_rounds),
            display_name=(display_name or email.split("@")[0])[:120],
            is_admin=is_admin_role(role),
            tenant_id=tenant_id,
            role=role.value,
        )
        session.add(user)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            # Also covers the race between two concurrent registrations.
            raise AuthError("An account with that email already exists.", 409) from None
        session.refresh(user)
        return user

    def register(
        self, session: Session, email: str, password: str, display_name: str = "",
        tenant_id: Optional[str] = None,
    ) -> User:
        email = self._normalize_email(email)
        role = Role.parse(getattr(self.settings, "default_user_role", "user"), Role.USER)
        if role not in self._SELF_SERVICE_ROLES:
            logger.warning(
                "DEFAULT_USER_ROLE=%s is not allowed for self-registration; using 'user'.", role.value,
            )
            role = Role.USER
        # Tenant is a SERVER-side decision, deliberately not taken from the
        # request: a self-service tenant field would let anyone join any tenant,
        # which is the whole isolation boundary.
        user = self._add_user(
            session, email, password, display_name, role,
            tenant_id or getattr(self.settings, "default_tenant_id", "default"),
        )
        logger.info("Registered user %s (role=%s)", user.user_id, user.role)
        return user

    def create_user(
        self, session: Session, actor: User, email: str, password: str, role: Role,
        display_name: str = "", tenant_id: Optional[str] = None,
    ) -> User:
        """An administrator creates an account. The actor's own rules apply: an
        admin creates user/manager/viewer in THEIR tenant; only a super_admin may
        create an admin or place an account in another tenant; nobody creates a
        super_admin through the API."""
        email = self._normalize_email(email)
        actor_role = Role.parse(actor.role, Role.USER)
        if not may_assign(actor_role, Role.USER, role):
            raise AuthError(f"Your role may not create a {role.value} account.", 403)
        target_tenant = actor.tenant_id
        if tenant_id and tenant_id != actor.tenant_id:
            if actor_role != Role.SUPER_ADMIN:
                raise AuthError("You may only create accounts in your own tenant.", 403)
            target_tenant = tenant_id
        user = self._add_user(session, email, password, display_name, role, target_tenant)
        logger.info("Account %s (%s) created by %s", user.user_id, role.value, actor.user_id)
        return user

    def provision_super_admin(
        self, session: Session, email: str, password: str, display_name: str = "",
        promote_existing: bool = False,
    ) -> User:
        """Create (or, explicitly, promote) a super_admin. Only the provisioning
        script calls this: there is no HTTP path to it."""
        email = self._normalize_email(email)
        existing = session.scalar(select(User).where(User.email == email))
        if existing is not None:
            if not promote_existing:
                raise AuthError("An account with that email already exists (use --promote).", 409)
            existing.role = Role.SUPER_ADMIN.value
            existing.is_admin = True
            existing.is_active = True
            session.commit()
            session.refresh(existing)
            return existing
        return self._add_user(
            session, email, password, display_name, Role.SUPER_ADMIN,
            getattr(self.settings, "default_tenant_id", "default"),
        )

    @staticmethod
    def has_super_admin(session: Session) -> bool:
        count = session.scalar(
            select(func.count(User.id)).where(
                User.role == Role.SUPER_ADMIN.value, User.is_active.is_(True)
            )
        )
        return bool(count)

    def authenticate(self, session: Session, email: str, password: str) -> User:
        email = self._normalize_email(email)
        user = session.scalar(select(User).where(User.email == email))

        # Same generic message AND the same bcrypt cost whether the account is
        # missing or the password is wrong, so neither the response nor its
        # timing can be used to enumerate registered emails.
        if user is None:
            burn_password_check(password, self.settings.bcrypt_rounds)
            raise AuthError("Invalid email or password.", 401)
        if not verify_password(password, user.password_hash):
            raise AuthError("Invalid email or password.", 401)
        if not user.is_active:
            raise AuthError("This account is disabled.", 403)

        # is_admin is a denormalised copy of role; keep the two in step. Config
        # never changes a role: revocation lives in change_role().
        derived = is_admin_role(Role.parse(user.role, Role.USER))
        if user.is_admin != derived:
            user.is_admin = derived
            session.commit()
        return user

    def change_password(
        self, session: Session, user: User, current_password: str, new_password: str,
        keep_session: Optional[str] = None,
    ) -> None:
        """Change a password after re-proving the old one, then end every other
        session so a stolen session does not outlive the change."""
        if not verify_password(current_password, user.password_hash):
            raise AuthError("Current password is incorrect.", 403)
        problem = password_problem(new_password, user.email, getattr(self.settings, "password_min_length", 8))
        if problem:
            raise AuthError(problem, 400)
        if verify_password(new_password, user.password_hash):
            raise AuthError("New password must differ from the current one.", 400)
        user.password_hash = hash_password(new_password, self.settings.bcrypt_rounds)
        session.commit()
        SessionService.revoke_all_for_user(
            session, user.user_id, "password_change", except_session=keep_session,
        )

    @staticmethod
    def get_by_user_id(session: Session, user_id: str) -> Optional[User]:
        return session.scalar(select(User).where(User.user_id == user_id))

    @staticmethod
    def total_users(session: Session) -> int:
        """Acceptance criterion 1: how many total users use the system."""
        return int(session.scalar(select(func.count(User.id))) or 0)

    @staticmethod
    def list_users(session: Session, limit: int = 100, offset: int = 0) -> list[User]:
        """All accounts, newest first — the admin user-management list.

        Distinct from the analytics `/users` endpoints (which join telemetry
        for activity counts): this is the account record itself, for an admin
        who needs to see or change who exists, not how active they've been.
        """
        return list(
            session.scalars(
                select(User).order_by(User.created_at.desc(), User.id.desc())
                .limit(limit).offset(offset)
            )
        )

    @staticmethod
    def search_users(
        session: Session, limit: int = 100, offset: int = 0, tenant_id: Optional[str] = None,
        q: Optional[str] = None, role: Optional[str] = None, is_active: Optional[bool] = None,
    ) -> tuple[list[User], int]:
        """Filtered, paginated accounts plus the total matching the filters.

        `tenant_id` confines the query to one tenant IN SQL; None spans tenants
        (platform super_admin only — the caller decides).
        """
        conditions = []
        if tenant_id is not None:
            conditions.append(User.tenant_id == tenant_id)
        if role:
            conditions.append(User.role == role)
        if is_active is not None:
            conditions.append(User.is_active == is_active)
        if q:
            needle = f"%{q.strip().lower().replace('%', '').replace('_', '')}%"
            conditions.append(
                func.lower(User.email).like(needle) | func.lower(User.display_name).like(needle)
            )
        total = int(session.scalar(select(func.count(User.id)).where(*conditions)) or 0)
        users = list(
            session.scalars(
                select(User).where(*conditions)
                .order_by(User.created_at.desc(), User.id.desc())
                .limit(limit).offset(offset)
            )
        )
        return users, total

    @staticmethod
    def _require_same_tenant(actor: User, target: User) -> None:
        """Only a platform super_admin manages accounts outside their own tenant.
        A foreign account is reported as missing, not forbidden: confirming that
        it exists is itself a disclosure."""
        if Role.parse(actor.role, Role.USER) == Role.SUPER_ADMIN:
            return
        if target.tenant_id != actor.tenant_id:
            raise AuthError("User not found.", 404)

    @staticmethod
    def change_role(
        session: Session, actor: User, target_user_id: str, new_role: Role,
    ) -> User:
        """Change one account's role, enforcing the rules above on the server.

        Raises AuthError (403 for a refused change, 404 for an unknown account).
        is_admin is re-derived from the new role in the same write, so the two
        can never disagree.
        """
        target = AuthService.get_by_user_id(session, target_user_id)
        if target is None:
            raise AuthError("User not found.", 404)
        AuthService._require_same_tenant(actor, target)
        if actor.user_id == target.user_id:
            raise AuthError("You cannot change your own role.", 403)
        actor_role = Role.parse(actor.role, Role.USER)
        target_role = Role.parse(target.role, Role.USER)
        if not may_assign(actor_role, target_role, new_role):
            raise AuthError(
                f"Your role may not change this account from {target_role.value} to {new_role.value}.",
                403,
            )
        target.role = new_role.value
        target.is_admin = is_admin_role(new_role)
        session.commit()
        session.refresh(target)
        logger.info(
            "Role change by %s: %s %s -> %s", actor.user_id, target.user_id,
            target_role.value, new_role.value,
        )
        return target

    @staticmethod
    def set_active(session: Session, actor: User, target_user_id: str, is_active: bool) -> User:
        """Activate or deactivate an account, under the same management rules."""
        target = AuthService.get_by_user_id(session, target_user_id)
        if target is None:
            raise AuthError("User not found.", 404)
        AuthService._require_same_tenant(actor, target)
        if actor.user_id == target.user_id:
            raise AuthError("You cannot deactivate your own account.", 403)
        if not may_manage(Role.parse(actor.role, Role.USER), Role.parse(target.role, Role.USER)):
            raise AuthError("Your role may not change this account.", 403)
        target.is_active = is_active
        session.commit()
        session.refresh(target)
        if not is_active:
            # Deactivation must cut access now, not when the access token lapses.
            SessionService.revoke_all_for_user(session, target.user_id, "deactivated")
        return target


    @staticmethod
    def _normalize_email(email: str) -> str:
        email = (email or "").strip().lower()
        # Not full RFC validation — just enough to reject obvious junk before it
        # becomes a unique-constraint row.
        if "@" not in email or email.startswith("@") or email.endswith("@"):
            raise AuthError("A valid email address is required.", 400)
        if len(email) > 320:
            raise AuthError("Email address is too long.", 400)
        return email


# ─── Role administration ─────────────────────────────────────────────────────
# Who may change whose role, decided here on the server. Nothing the frontend
# sends is trusted without passing these checks.
#
#   super_admin  may set a non-super_admin account to user/manager/viewer/admin,
#                i.e. promote to admin and revoke admin.
#   admin        may set a user/manager/viewer account to user/manager/viewer.
#                Admins cannot grant admin, touch admin accounts, or touch
#                super_admins.
#   everyone     cannot change their own role, and cannot assign super_admin
#                through the API. super_admin is bootstrapped from
#                AUTH_ADMIN_EMAILS only.

_ADMIN_MANAGEABLE = frozenset({Role.USER, Role.MANAGER, Role.VIEWER})
_SUPER_ASSIGNABLE = frozenset({Role.USER, Role.MANAGER, Role.VIEWER, Role.ADMIN})
_ADMIN_ASSIGNABLE = frozenset({Role.USER, Role.MANAGER, Role.VIEWER})


def may_manage(actor_role: Role, target_role: Role) -> bool:
    """Whether an actor may change an existing account of this role at all."""
    if actor_role == Role.SUPER_ADMIN:
        return target_role != Role.SUPER_ADMIN
    if actor_role == Role.ADMIN:
        return target_role in _ADMIN_MANAGEABLE
    return False


def may_assign(actor_role: Role, target_role: Role, new_role: Role) -> bool:
    """Whether an actor may move an account from target_role to new_role."""
    if not may_manage(actor_role, target_role):
        return False
    if actor_role == Role.SUPER_ADMIN:
        return new_role in _SUPER_ASSIGNABLE
    return new_role in _ADMIN_ASSIGNABLE


_auth_service: Optional[AuthService] = None


def get_auth_service() -> AuthService:
    global _auth_service
    if _auth_service is None:
        _auth_service = AuthService()
    return _auth_service
