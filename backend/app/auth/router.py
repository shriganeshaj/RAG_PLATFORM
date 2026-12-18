"""
Authentication endpoints.

Sessions are cookie-based for the browser app: an HttpOnly access cookie, a
rotating HttpOnly refresh cookie scoped to /api/auth, and a CSRF token the SPA
echoes in a header (see app/auth/cookies.py). API clients may send
`Authorization: Bearer <access token>` instead, obtained by logging in with the
header `X-Token-Delivery: body`; that token expires with the access lifetime and
is tied to the same revocable server-side session.

Login and logout emit USER_LOGIN / USER_LOGOUT through the central tracker. No
password is ever echoed into a response, a log line or an event payload.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app import audit
from app.auth.cookies import (
    CSRF_HEADER, REFRESH_COOKIE, SESSION_COOKIE, clear_auth_cookies, origin_allowed,
    set_auth_cookies,
)
from app.auth.deps import get_current_user, get_db, require_admin
from app.auth.models import AuthSession, User
from app.auth.rbac import Role
from app.auth.security import bearer_token, csrf_matches, decode_access_token
from app.auth.service import AuthError, AuthService, get_auth_service, may_manage
from app.auth.sessions import IssuedSession, SessionError, SessionService, get_session_service
from app.auth.throttle import LoginThrottle, Throttled, get_login_throttle
from app.core.config import get_settings
from app.core.hardening import client_ip
from app.core.logger import get_logger
from app.telemetry import EventType, set_user_id, track_event

router = APIRouter(prefix="/api/auth", tags=["auth"])
logger = get_logger(__name__)


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    # Bounded so an absurd input cannot become a bcrypt denial-of-service; the
    # SHA-256 pre-hash means length carries no other risk.
    password: str = Field(min_length=8, max_length=256)
    display_name: str = Field(default="", max_length=120)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)


class UserResponse(BaseModel):
    user_id: str
    email: str
    display_name: str
    is_admin: bool
    role: str = "user"
    tenant_id: str = "default"
    created_at: Optional[str] = None
    last_active_at: Optional[str] = None


class SessionResponse(BaseModel):
    user: UserResponse
    expires_in_seconds: int
    # Only present when the client asked for it with `X-Token-Delivery: body`.
    # Browsers never get the token in a response body, so script on the page has
    # nothing to steal; the cookie is HttpOnly.
    access_token: Optional[str] = None
    token_type: Optional[str] = None


#: Kept so existing imports of the old name keep working.
TokenResponse = SessionResponse


def _to_response(user: User) -> UserResponse:
    return UserResponse(
        user_id=user.user_id,
        email=user.email,
        display_name=user.display_name,
        is_admin=user.is_admin,
        role=user.role,
        tenant_id=user.tenant_id,
        created_at=user.created_at.isoformat() if user.created_at else None,
        last_active_at=user.last_active_at.isoformat() if user.last_active_at else None,
    )


def _require_auth_configured() -> None:
    settings = get_settings()
    if not settings.auth_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is disabled (AUTH_ENABLED=false).",
        )
    if not settings.jwt_secret:
        # Refuse rather than sign with a default: a predictable signing key is
        # worse than no auth, because it looks like security.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured: set JWT_SECRET.",
        )


def _ip(request: Request) -> str:
    return client_ip(request, get_settings().trusted_proxies)


def _throttled(exc: Throttled) -> HTTPException:
    minutes = max(1, -(-exc.retry_after // 60))
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=f"Too many attempts. Try again in {minutes} minute{'s' if minutes != 1 else ''}.",
        headers={"Retry-After": str(exc.retry_after)},
    )


def _session_response(
    request: Request, response: Response, user: User, issued: IssuedSession,
) -> SessionResponse:
    set_auth_cookies(response, issued.access_token, issued.refresh_token, issued.session_id)
    body = SessionResponse(user=_to_response(user), expires_in_seconds=issued.expires_in_seconds)
    if request.headers.get("x-token-delivery", "").lower() == "body":
        body.access_token = issued.access_token
        body.token_type = "bearer"
    return body


def _csrf_ok(request: Request, session_id: str) -> bool:
    return origin_allowed(request) and csrf_matches(
        request.headers.get(CSRF_HEADER), session_id, get_settings().jwt_secret
    )


@router.post("/register", response_model=SessionResponse, response_model_exclude_none=True, status_code=201)
def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    auth: AuthService = Depends(get_auth_service),
    sessions: SessionService = Depends(get_session_service),
    throttle: LoginThrottle = Depends(get_login_throttle),
) -> SessionResponse:
    _require_auth_configured()
    if not get_settings().registration_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Self-registration is disabled. Ask an administrator to create your account.",
        )
    ip = _ip(request)
    try:
        throttle.check_register(db, ip)
    except Throttled as exc:
        audit.record("auth.register", request=request, outcome="denied", detail={"reason": "throttled"})
        raise _throttled(exc) from None
    throttle.record_register(db, ip)
    try:
        user = auth.register(db, payload.email, payload.password, payload.display_name)
    except AuthError as exc:
        audit.record(
            "auth.register", request=request, outcome="failure",
            target_id=audit.identifier_digest(payload.email), detail={"status": exc.status_code},
        )
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
    audit.record(
        "auth.register", actor=user, request=request, target_type="user", target_id=user.user_id,
    )

    # Attribute the remainder of this request (and its telemetry row) to the new
    # user, who was anonymous when it arrived.
    set_user_id(user.user_id)
    track_event(EventType.USER_LOGIN, {"method": "register"}, user_id=user.user_id)
    issued = sessions.create(db, user, ip=ip, user_agent=request.headers.get("user-agent", ""))
    return _session_response(request, response, user, issued)


@router.post("/login", response_model=SessionResponse, response_model_exclude_none=True)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    auth: AuthService = Depends(get_auth_service),
    sessions: SessionService = Depends(get_session_service),
    throttle: LoginThrottle = Depends(get_login_throttle),
) -> SessionResponse:
    _require_auth_configured()
    ip = _ip(request)
    email = payload.email.strip().lower()
    # Checked before the password so a locked caller learns nothing about whether
    # their guess was right.
    try:
        throttle.check(db, email, ip)
    except Throttled as exc:
        audit.record(
            "auth.login", request=request, outcome="denied",
            target_id=audit.identifier_digest(email), detail={"reason": "throttled"},
        )
        raise _throttled(exc) from None
    try:
        user = auth.authenticate(db, payload.email, payload.password)
    except AuthError as exc:
        if exc.status_code == 401:
            throttle.record_failure(db, email, ip)
        # A failed sign-in is the single most useful security event. The address
        # is stored as a pseudonym: it may not be an account at all.
        audit.record(
            "auth.login", request=request, outcome="failure",
            target_id=audit.identifier_digest(email), detail={"status": exc.status_code},
        )
        # No explicit track_error here: the middleware already records any 4xx as
        # an AUTH_ERROR for this endpoint. Nothing about the attempt, least of all
        # the submitted credentials, is worth storing beyond that.
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    throttle.clear_success(db, email, ip)
    set_user_id(user.user_id)
    track_event(EventType.USER_LOGIN, {"method": "password"}, user_id=user.user_id)
    audit.record("auth.login", actor=user, request=request, target_type="user", target_id=user.user_id)
    issued = sessions.create(db, user, ip=ip, user_agent=request.headers.get("user-agent", ""))
    return _session_response(request, response, user, issued)


@router.post("/refresh", response_model=SessionResponse, response_model_exclude_none=True)
def refresh(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    sessions: SessionService = Depends(get_session_service),
) -> SessionResponse:
    """Exchange the refresh cookie for a fresh access + refresh pair. The old
    refresh token dies; presenting it again later revokes the whole session."""
    _require_auth_configured()
    presented = request.cookies.get(REFRESH_COOKIE, "")
    sid = sessions.session_for_refresh(db, presented)
    if not sid or not _csrf_ok(request, sid):
        audit.record(
            "auth.refresh", request=request, outcome="denied",
            detail={"reason": "csrf" if sid else "no_valid_session"},
        )
        # A request with no valid refresh cookie and one that fails CSRF look the
        # same on purpose.
        if sid:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF validation failed.")
        clear_auth_cookies(response)
        raise HTTPException(status_code=401, detail="Session expired. Please sign in again.")
    try:
        user, issued = sessions.refresh(db, presented)
    except SessionError:
        # Presenting an already-rotated refresh token is how a stolen one is caught.
        audit.record("auth.refresh", request=request, outcome="denied", detail={"reason": "token_reuse_or_expired"})
        clear_auth_cookies(response)
        raise HTTPException(status_code=401, detail="Session expired. Please sign in again.") from None
    return _session_response(request, response, user, issued)


@router.get("/me", response_model=UserResponse)
def me(user: User = Depends(get_current_user)) -> UserResponse:
    return _to_response(user)


@router.post("/logout", status_code=204, response_model=None)
def logout(
    request: Request,
    response: Response,
    authorization: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
    sessions: SessionService = Depends(get_session_service),
) -> Response:
    """End this session on the server and clear the cookies.

    Idempotent: with nothing (or something already expired) to end it still
    clears the cookies and answers 204. The session is located from the access
    token if it is still valid, otherwise from the refresh cookie, so a user whose
    access token lapsed can still sign out properly. A cookie-authenticated
    logout needs the CSRF header like any other state change.

    `response_model=None` is required, not decorative: this module uses
    `from __future__ import annotations`, so FastAPI would resolve the return
    annotation oddly and reject a 204.
    """
    settings = get_settings()
    sid: Optional[str] = None
    via_cookie = False
    if settings.auth_usable:
        token = bearer_token(authorization)
        if not token:
            token = request.cookies.get(SESSION_COOKIE) or None
            via_cookie = token is not None
        claims = decode_access_token(token, settings.jwt_secret, settings.jwt_algorithm) if token else None
        if claims and claims.get("sid"):
            sid = str(claims["sid"])
        else:
            sid = sessions.session_for_refresh(db, request.cookies.get(REFRESH_COOKIE, ""))
            via_cookie = sid is not None
        if sid and via_cookie and not _csrf_ok(request, sid):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF validation failed.")
        if sid:
            row = db.get(AuthSession, sid)
            sessions.revoke(db, sid, "logout")
            if row is not None:
                track_event(EventType.USER_LOGOUT, {}, user_id=row.user_id)
                audit.record(
                    "auth.logout", actor=SimpleNamespace(user_id=row.user_id), request=request,
                    target_type="user", target_id=row.user_id,
                )
    out = Response(status_code=204)
    clear_auth_cookies(out)
    return out


@router.post("/logout-all", status_code=204, response_model=None)
def logout_all(
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    sessions: SessionService = Depends(get_session_service),
) -> Response:
    """Sign this account out everywhere (lost laptop, suspected compromise)."""
    sessions.revoke_all_for_user(db, user.user_id, "logout_all")
    track_event(EventType.USER_LOGOUT, {"scope": "all"}, user_id=user.user_id)
    audit.record("auth.logout_all", actor=user, request=request, target_type="user", target_id=user.user_id)
    out = Response(status_code=204)
    clear_auth_cookies(out)
    return out


@router.post("/password", status_code=204, response_model=None)
def change_password(
    payload: PasswordChangeRequest,
    request: Request,
    authorization: Optional[str] = Header(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    auth: AuthService = Depends(get_auth_service),
) -> Response:
    """Change your own password. Every other session of this account is ended;
    this one stays signed in."""
    settings = get_settings()
    token = bearer_token(authorization) or request.cookies.get(SESSION_COOKIE) or ""
    claims = decode_access_token(token, settings.jwt_secret, settings.jwt_algorithm) or {}
    try:
        auth.change_password(
            db, user, payload.current_password, payload.new_password,
            keep_session=str(claims["sid"]) if claims.get("sid") else None,
        )
    except AuthError as exc:
        audit.record(
            "auth.password_change", actor=user, request=request, outcome="failure",
            target_type="user", target_id=user.user_id, detail={"status": exc.status_code},
        )
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
    audit.record(
        "auth.password_change", actor=user, request=request, target_type="user", target_id=user.user_id,
    )
    return Response(status_code=204)


# ─── Admin: user management ──────────────────────────────────────────────────
# "Admin can access every normal user account" at the data level is already
# true via /api/analytics/users (activity) — these two endpoints are the
# account-management counterpart: see every account, create one, and change it
# (activate/deactivate, reassign role). super_admin is never assignable here: the
# first one is created with scripts/provision_admin.py.


class AdminUserResponse(UserResponse):
    role: str
    is_active: bool


class AdminUserListResponse(BaseModel):
    users: list[AdminUserResponse]
    limit: int
    offset: int
    total: int


class AdminUserUpdateRequest(BaseModel):
    is_active: Optional[bool] = None
    role: Optional[str] = None


def _to_admin_response(user: User) -> AdminUserResponse:
    return AdminUserResponse(**_to_response(user).model_dump(), is_active=user.is_active)


@router.get("/admin/users", response_model=AdminUserListResponse)
def admin_list_users(
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    q: Optional[str] = Query(default=None, max_length=100),
    role: Optional[str] = Query(default=None, max_length=32),
    is_active: Optional[bool] = None,
    db: Session = Depends(get_db),
    admin: Optional[User] = Depends(require_admin),
) -> AdminUserListResponse:
    """Accounts of the caller's own tenant; a platform super_admin (or the
    machine token) sees every tenant's."""
    tenant_id = None
    if admin is not None and Role.parse(admin.role, Role.USER) != Role.SUPER_ADMIN:
        tenant_id = admin.tenant_id
    users, total = AuthService.search_users(
        db, limit=limit, offset=offset, tenant_id=tenant_id, q=q,
        role=role.strip().lower() if role else None, is_active=is_active,
    )
    return AdminUserListResponse(
        users=[_to_admin_response(u) for u in users], limit=limit, offset=offset, total=total,
    )


@router.patch("/admin/users/{user_id}", response_model=AdminUserResponse)
def admin_update_user(
    user_id: str,
    payload: AdminUserUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(get_current_user),
) -> AdminUserResponse:
    """Change an account's role and/or activation.

    The actor must be a signed-in user — a machine X-Admin-Token has no identity,
    so it cannot be the party that changes someone's role. Every rule lives in
    AuthService.change_role / set_active; this handler only translates refusals
    into HTTP status codes.
    """
    if payload.is_active is None and payload.role is None:
        raise HTTPException(status_code=400, detail="Nothing to update.")

    before = AuthService.get_by_user_id(db, user_id)
    before_state = {"role": before.role, "is_active": before.is_active} if before else {}
    try:
        if payload.role is not None:
            normalized = payload.role.strip().lower()
            if normalized not in {r.value for r in Role}:
                raise HTTPException(status_code=400, detail=f"Unknown role {payload.role!r}.")
            user = AuthService.change_role(db, actor, user_id, Role(normalized))
        if payload.is_active is not None:
            user = AuthService.set_active(db, actor, user_id, payload.is_active)
    except AuthError as exc:
        audit.record(
            "user.update", actor=actor, request=request, outcome="denied", target_type="user",
            target_id=user_id,
            detail={"requested": payload.model_dump(exclude_none=True), "status": exc.status_code},
        )
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
    # A role or activation change alters what this tenant's callers may read: move the access epoch so no cached
    # ranking or answer built under the old rules is reachable on any worker.
    from app.core.cache_versions import bump_access_if_open

    bump_access_if_open(user.tenant_id, "user role/activation change")
    # Role and activation changes are privilege changes: record before AND after.
    audit.record(
        "user.update", actor=actor, request=request, target_type="user", target_id=user_id,
        tenant_id=user.tenant_id,
        detail={"before": before_state, "after": {"role": user.role, "is_active": user.is_active}},
    )
    return _to_admin_response(user)


class AdminCreateUserRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=8, max_length=256)
    display_name: str = Field(default="", max_length=120)
    role: str = Field(default="user", max_length=32)
    # Honoured only for a super_admin; anyone else is confined to their own tenant.
    tenant_id: Optional[str] = Field(default=None, max_length=64)

    @field_validator("tenant_id")
    @classmethod
    def _not_reserved(cls, value):
        # "global" keys the platform guardrail policy row; a tenant of that name would share it.
        if value is not None and value.strip().lower() == "global":
            raise ValueError("'global' is reserved and cannot be used as a tenant id")
        return value


@router.post("/admin/users", response_model=AdminUserResponse, status_code=201)
def admin_create_user(
    payload: AdminCreateUserRequest,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(get_current_user),
    auth: AuthService = Depends(get_auth_service),
) -> AdminUserResponse:
    """Create an account in the actor's tenant. The only way to onboard users when
    self-registration is off. Role and tenant rules are enforced in
    AuthService.create_user, not trusted from the request."""
    normalized = payload.role.strip().lower()
    if normalized not in {r.value for r in Role}:
        raise HTTPException(status_code=400, detail=f"Unknown role {payload.role!r}.")
    try:
        user = auth.create_user(
            db, actor, payload.email, payload.password, Role(normalized),
            payload.display_name, payload.tenant_id,
        )
    except AuthError as exc:
        audit.record(
            "user.create", actor=actor, request=request, outcome="denied", target_type="user",
            target_id=audit.identifier_digest(payload.email), detail={"status": exc.status_code},
        )
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
    audit.record(
        "user.create", actor=actor, request=request, target_type="user", target_id=user.user_id,
        tenant_id=user.tenant_id, detail={"role": user.role},
    )
    return _to_admin_response(user)


@router.post("/admin/users/{user_id}/revoke-sessions", status_code=204, response_model=None)
def admin_revoke_sessions(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(get_current_user),
    sessions: SessionService = Depends(get_session_service),
) -> Response:
    """Force a user to sign in again everywhere. Same management rules as
    changing their role: an admin cannot reach an admin or another tenant."""
    target = AuthService.get_by_user_id(db, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found.")
    try:
        AuthService._require_same_tenant(actor, target)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
    if actor.user_id != target.user_id and not may_manage(
        Role.parse(actor.role, Role.USER), Role.parse(target.role, Role.USER)
    ):
        raise HTTPException(status_code=403, detail="Your role may not change this account.")
    sessions.revoke_all_for_user(db, target.user_id, "admin_revoked")
    audit.record(
        "user.sessions_revoked", actor=actor, request=request, target_type="user",
        target_id=target.user_id, tenant_id=target.tenant_id,
    )
    return Response(status_code=204)
