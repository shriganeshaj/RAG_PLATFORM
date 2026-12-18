"""
Authentication / authorization dependencies.

Three levels, because the platform has to serve all three at once:

  get_current_user_optional : anonymous is fine. Every pre-existing endpoint
                              keeps working unauthenticated; telemetry simply
                              attributes those requests to no user.
  get_current_user          : 401 unless authenticated.
  require_admin             : aggregate analytics. Satisfied by an admin user OR
                              by ANALYTICS_ADMIN_TOKEN (machine/dashboard access
                              with no login).

`require_self_or_admin` is the guard that stops one user reading another user's
analytics — the spec's explicit requirement.
"""
from __future__ import annotations

import hmac
from typing import Generator, Optional

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.auth.authorization import (
    AccessScope,
    AuthorizationError,
    AuthorizationService,
    Identity,
    get_authorization_service,
)
from app.auth.models import User
from app.auth.rbac import Permission, Role, is_admin_role
from app.auth.cookies import CSRF_HEADER, SAFE_METHODS, SESSION_COOKIE, origin_allowed
from app.auth.security import bearer_token, csrf_matches, decode_access_token
from app.auth.sessions import SessionService
from app.auth.service import AuthService, get_auth_service
from app.core.config import get_settings
from app.core.logger import get_logger
from app.db.sql import session_scope

logger = get_logger(__name__)


def get_db() -> Generator[Session, None, None]:
    """Request-scoped SQLAlchemy session."""
    session = session_scope()
    try:
        yield session
    finally:
        session.close()


def get_current_user_optional(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
    auth: AuthService = Depends(get_auth_service),
) -> Optional[User]:
    """Resolve the caller if they presented a valid credential, else None.

    The credential is `Authorization: Bearer` (API clients) or the HttpOnly
    session cookie (the browser app). Either way it must name a LIVE server-side
    session and an ACTIVE user; the user's role and tenant are re-read from the
    database, never trusted from the token, so disabling an account, revoking
    admin or logging out takes effect on the next request.

    A bad or expired credential degrades to None (the endpoint then answers 401
    or, where anonymous is allowed, treats the caller as anonymous). The one
    exception is a cookie-authenticated state-changing request that fails the
    CSRF check: that raises 403, because it is an attack rather than a stale tab.
    """
    settings = get_settings()
    if not settings.auth_usable:
        return None

    bearer = bearer_token(authorization)
    via_cookie = False
    token = bearer
    if not token:
        token = request.cookies.get(SESSION_COOKIE) or None
        via_cookie = token is not None
    if not token:
        return None

    claims = decode_access_token(token, settings.jwt_secret, settings.jwt_algorithm)
    if not claims or not claims.get("sub") or not claims.get("sid"):
        # No `sid` means no session row to revoke: such a token is refused.
        return None

    if via_cookie and request.method not in SAFE_METHODS:
        if not origin_allowed(request) or not csrf_matches(
            request.headers.get(CSRF_HEADER), str(claims["sid"]), settings.jwt_secret
        ):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF validation failed.")

    if not SessionService.is_live(db, str(claims["sid"]), str(claims["sub"])):
        return None

    user = auth.get_by_user_id(db, str(claims["sub"]))
    if user is None or not user.is_active:
        return None
    return user


def get_current_user(
    user: Optional[User] = Depends(get_current_user_optional),
) -> User:
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def _admin_token_matches(supplied: Optional[str]) -> bool:
    """Compare against ANALYTICS_ADMIN_TOKEN in constant time.

    `compare_digest` rather than `==` so the comparison cannot be timed to
    recover the token a character at a time.
    """
    configured = get_settings().analytics_admin_token
    if not configured or not supplied:
        return False
    # Compared as bytes: str operands must be ASCII, and a header carrying any other
    # character would otherwise raise TypeError (an HTTP 500) instead of just failing.
    return hmac.compare_digest(supplied.encode("utf-8", "surrogatepass"), configured.encode("utf-8"))


def require_admin(
    x_admin_token: Optional[str] = Header(default=None),
    user: Optional[User] = Depends(get_current_user_optional),
) -> Optional[User]:
    """Gate admin-only endpoints (aggregate analytics, account management).

    Passes for an admin user, or for a correct X-Admin-Token. Anything else is
    refused: 401 when the caller is anonymous, 403 when they are signed in but
    not an admin. There is deliberately no "open when unconfigured" fallback —
    an admin API that is open by default is not an admin API.
    """
    if _admin_token_matches(x_admin_token):
        return user
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if is_admin_role(Role.parse(user.role, Role.USER)):
        return user
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Admin access required.",
    )


def refuse_anonymous() -> None:
    """Raise unless this deployment is *explicitly* open, for a caller with no
    valid credential.

      * authentication on and working  -> 401, sign in.
      * authentication on, no JWT_SECRET -> 503. Misconfigured; the old behaviour
        (quietly serve everyone) is exactly how an unprotected deployment ships.
      * AUTH_ENABLED=false outside production -> returns, the open dev mode.
      * AUTH_ENABLED=false in production -> 503.
    """
    settings = get_settings()
    if settings.auth_usable:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if settings.auth_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is enabled but not configured (JWT_SECRET is unset).",
        )
    if settings.is_production:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is disabled; refusing to serve requests in production.",
        )


def get_identity(
    user: Optional[User] = Depends(get_current_user_optional),
) -> Identity:
    """The caller as the authorization layer sees them.

    Anonymous callers are refused (see refuse_anonymous) except on a deployment
    that explicitly turned authentication off outside production, where they
    become a VIEWER in the default tenant, as before.
    """
    if user is not None:
        return Identity.from_user(user)
    refuse_anonymous()
    return Identity.anonymous(get_settings().default_tenant_id)


#: Roles that may see operational data (traces, metrics, evaluation) for their
#: own tenant. Plain users and viewers use the product; they do not inspect it.
OPS_ROLES = frozenset({Role.SUPER_ADMIN, Role.ADMIN, Role.MANAGER})


def _machine_identity() -> Identity:
    """Identity for a caller authenticated only by X-Admin-Token: platform-wide
    read access with no user behind it, so it can never be the actor of a write
    that needs attributing."""
    return Identity(
        user_id=None, tenant_id=get_settings().default_tenant_id,
        role=Role.SUPER_ADMIN, is_admin=True,
    )


def require_ops_access(
    x_admin_token: Optional[str] = Header(default=None),
    user: Optional[User] = Depends(get_current_user_optional),
) -> Identity:
    """Manager and above (or the machine token) may read operational data.

    Scoping to the caller's tenant is the endpoint's job, via `tenant_scope`.
    On a deployment with no auth configured this stays open, like every other
    pre-existing endpoint.
    """
    if _admin_token_matches(x_admin_token):
        return _machine_identity()
    if user is None:
        refuse_anonymous()
        return Identity.anonymous(get_settings().default_tenant_id)
    identity = Identity.from_user(user)
    if identity.role not in OPS_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Manager access required.",
        )
    return identity


def tenant_scope(identity: Identity) -> Optional[str]:
    """The tenant a query must be confined to, or None for "every tenant".

    Only a platform super_admin (or the machine token, or an open deployment's
    identity-less caller) spans tenants. Everyone else is confined, and the
    confinement is applied in the query, not to its result.
    """
    if identity.user_id is None or identity.role == Role.SUPER_ADMIN:
        return None
    return identity.tenant_id


def require_platform_admin(
    x_admin_token: Optional[str] = Header(default=None),
    user: Optional[User] = Depends(get_current_user_optional),
) -> Optional[User]:
    """Platform-wide data (global analytics, system health, benchmarks).

    These span every tenant, so a tenant admin must not reach them: the
    telemetry tables carry no tenant column to scope them by. super_admin, or the
    machine token.
    """
    if _admin_token_matches(x_admin_token):
        return user
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if Role.parse(user.role, Role.USER) == Role.SUPER_ADMIN:
        return user
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN, detail="Platform administrator access required.",
    )


def require_super_admin_user(user: User = Depends(get_current_user)) -> User:
    """A real super_admin account, never the machine token: writes to platform
    configuration must be attributable to a person."""
    if Role.parse(user.role, Role.USER) != Role.SUPER_ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Platform administrator access required.",
        )
    return user


def authorize_collection(
    identity: Identity, collection_id: str,
    permission: Permission = Permission.KNOWLEDGE_BASE_READ,
    store=None,
) -> AccessScope:
    """Resolve a caller's scope over one collection, as an HTTP-shaped failure.

    Not a FastAPI dependency because the collection id arrives in a request
    BODY on the chat endpoints and in the PATH on the collection endpoints;
    one helper called from both keeps the refusal semantics identical either
    way.

    `store` is the metadata store the CALLING endpoint was given. Passing it
    matters: the endpoint's store is substitutable through FastAPI's dependency
    overrides, and an authorization service that quietly opened its own would
    be answering questions about a different database than the one the request
    is about.
    """
    service = AuthorizationService(metadata_store=store) if store is not None else (
        get_authorization_service()
    )
    try:
        return service.authorize(identity, collection_id, permission)
    except AuthorizationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


def require_self_or_admin(
    user_id: str,
    x_admin_token: Optional[str] = Header(default=None),
    user: Optional[User] = Depends(get_current_user_optional),
) -> str:
    """Authorize access to ONE user's analytics.

    A normal user may read only their own. Without this, per-user drill-down
    would let any authenticated caller enumerate another user's activity by
    changing the path parameter.
    """
    if _admin_token_matches(x_admin_token):
        return user_id
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if Role.parse(user.role, Role.USER) == Role.SUPER_ADMIN or user.user_id == user_id:
        return user_id
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="You may only access your own analytics.",
    )
