"""
Session cookies and CSRF checks.

Three cookies, each with a different job:

  rag_session  access JWT, HttpOnly. Scripts cannot read it, so an XSS cannot
               walk away with a credential (the reason it is not in localStorage).
  rag_refresh  refresh token, HttpOnly, scoped to /api/auth so it is not sent on
               ordinary API calls at all.
  rag_csrf     readable by the SPA, which echoes it in X-CSRF-Token. The server
               checks the header against an HMAC of the session id (see
               security.csrf_token_for), so a cookie planted from elsewhere fails.

CSRF is enforced only when the credential arrived as a cookie. A request that
carries `Authorization: Bearer` was deliberately built by code holding the token;
a browser never attaches that header on its own, so it cannot be forged
cross-site.
"""
from __future__ import annotations

from typing import Optional
from urllib.parse import urlparse

from fastapi import Request, Response

from app.auth.security import csrf_token_for
from app.core.config import get_settings

SESSION_COOKIE = "rag_session"
REFRESH_COOKIE = "rag_refresh"
CSRF_COOKIE = "rag_csrf"
CSRF_HEADER = "x-csrf-token"
REFRESH_PATH = "/api/auth"

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _common(settings) -> dict:
    return {
        "secure": settings.cookie_secure,
        "samesite": settings.auth_cookie_samesite,
        "domain": settings.auth_cookie_domain or None,
    }


def set_auth_cookies(response: Response, access_token: str, refresh_token: str, session_id: str) -> str:
    """Attach all three cookies; returns the CSRF token for the response body."""
    settings = get_settings()
    refresh_age = settings.refresh_token_expire_days * 86400
    csrf = csrf_token_for(session_id, settings.jwt_secret)
    response.set_cookie(
        SESSION_COOKIE, access_token, max_age=settings.jwt_expire_minutes * 60,
        httponly=True, path="/", **_common(settings),
    )
    response.set_cookie(
        REFRESH_COOKIE, refresh_token, max_age=refresh_age,
        httponly=True, path=REFRESH_PATH, **_common(settings),
    )
    response.set_cookie(
        CSRF_COOKIE, csrf, max_age=refresh_age, httponly=False, path="/", **_common(settings),
    )
    return csrf


def clear_auth_cookies(response: Response) -> None:
    settings = get_settings()
    domain = settings.auth_cookie_domain or None
    response.delete_cookie(SESSION_COOKIE, path="/", domain=domain)
    response.delete_cookie(REFRESH_COOKIE, path=REFRESH_PATH, domain=domain)
    response.delete_cookie(CSRF_COOKIE, path="/", domain=domain)


def origin_allowed(request: Request) -> bool:
    """For a cookie-authenticated unsafe request: does Origin (when the browser
    sent one) name this site or a configured frontend? A missing Origin is
    allowed — non-browser clients omit it, and the CSRF token still applies."""
    origin = request.headers.get("origin")
    if not origin:
        return True
    if origin in get_settings().cors_origin_list:
        return True
    host = request.headers.get("host", "")
    parsed = urlparse(origin)
    return bool(host) and parsed.netloc == host
