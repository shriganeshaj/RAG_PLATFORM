"""Edge and deployment hardening that belongs in the app itself.

A reverse proxy / load balancer terminates TLS and enforces coarse limits in
front of this app (see deploy/nginx.conf), but the app must not RELY on that
being configured: each control below is a second line of defence that holds when
the proxy is missing or misconfigured.

  * validate_production_settings - refuse to start a production deployment that
    would be open to the world (no JWT secret, RBAC off, ...).
  * SecurityHeadersMiddleware    - nosniff / frame / referrer / HSTS headers.
  * client_ip                    - the REAL client behind trusted proxies, so
    per-IP rate limiting does not put every user in one bucket.
  * read_upload_capped / check_upload_name - bounded memory per upload and an
    extension allowlist, instead of `await file.read()` of anything.
"""
from __future__ import annotations

import ipaddress
import os
from pathlib import Path
from typing import Iterable, Optional

from fastapi import HTTPException, UploadFile, status
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from app.core.logger import get_logger

logger = get_logger(__name__)

# What the parsers actually understand (parsers.parse_document_structured), as a
# set of lowercase suffixes. Anything else was silently parsed as plain text,
# which made an .exe upload "work" and then fail confusingly or index garbage.
ALLOWED_UPLOAD_EXTENSIONS = frozenset({
    ".pdf", ".docx", ".xlsx", ".xlsm", ".csv", ".txt", ".md",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff",
})


# ─── Production safety ───────────────────────────────────────────────────────

class InsecureConfiguration(RuntimeError):
    """A production deployment was started with settings that leave it open."""


_WEAK_SECRETS = frozenset({
    "secret", "changeme", "change-me", "change_me", "your-secret-here", "your_secret_here",
    "jwt-secret", "jwt_secret", "supersecret", "super-secret", "password", "default",
    "test-secret", "dev-secret", "development", "example", "replace-me", "replace_me",
})


def _looks_like_placeholder(secret: str) -> bool:
    """A well-known weak word (alone or repeated to reach the length check), or too
    few distinct characters to be random."""
    flat = "".join(ch for ch in secret.lower() if ch.isalnum())
    if len(set(secret)) < 10:
        return True
    for word in _WEAK_SECRETS:
        w = "".join(ch for ch in word if ch.isalnum())
        if w and flat.replace(w, "") == "":
            return True
    return False


def _is_production(settings) -> bool:
    if hasattr(settings, "is_production"):
        return bool(settings.is_production)
    return str(getattr(settings, "app_env", "development")).strip().lower() == "production"


def production_problems(settings) -> list[str]:
    """Everything that would make this deployment unsafe to expose, as readable
    sentences. Empty when the settings are acceptable for production."""
    problems: list[str] = []
    secret = getattr(settings, "jwt_secret", "") or ""
    minimum = int(getattr(settings, "jwt_min_secret_length", 32))
    if not getattr(settings, "auth_enabled", True):
        problems.append("AUTH_ENABLED=false: every endpoint is open to anonymous callers.")
    elif not secret:
        problems.append(
            "JWT_SECRET is empty: authentication cannot issue tokens and every protected "
            "endpoint answers 503."
        )
    elif len(secret) < minimum:
        problems.append(f"JWT_SECRET is only {len(secret)} characters; use at least {minimum} random ones.")
    elif _looks_like_placeholder(secret):
        problems.append("JWT_SECRET is a placeholder or low-entropy value; generate a random one.")
    if not getattr(settings, "rbac_enabled", False):
        problems.append("RBAC_ENABLED=false: set it to true so the intent is explicit (permissions are "
                        "enforced whenever authentication is on, but the flag should say so).")
    origins = [o.strip() for o in str(getattr(settings, "cors_origins", "")).split(",") if o.strip()]
    insecure = [
        o for o in origins
        if o == "*" or (o.startswith("http://") and not o.startswith(("http://localhost", "http://127.0.0.1")))
    ]
    if insecure:
        problems.append(f"CORS_ORIGINS allows insecure/wildcard origin(s) {insecure}; use https:// origins.")
    if getattr(settings, "auth_cookie_secure", None) is False:
        problems.append("AUTH_COOKIE_SECURE=false: session cookies would travel over plain HTTP.")
    if getattr(settings, "auth_cookie_samesite", "lax") == "none":
        problems.append("AUTH_COOKIE_SAMESITE=none exposes the session to cross-site requests.")
    if getattr(settings, "registration_enabled", True):
        problems.append(
            "REGISTRATION_ENABLED=true: anyone who can reach the API can create an account in the "
            "default tenant. Set REGISTRATION_ENABLED=false and create accounts as an administrator."
        )
    # The Anthropic provider always verifies; the switch only governs the
    # OpenAI-compatible chat endpoint and the legacy BGE embedding endpoint.
    chat_unverified = (
        getattr(settings, "llm_provider", "openai_compatible") != "anthropic"
        and not getattr(settings, "llm_ca_bundle", "")
        and not getattr(settings, "llm_verify_ssl", True)
    )
    if chat_unverified:
        problems.append("LLM_VERIFY_SSL=false: prompts, documents and the API key travel over "
                        "unverified TLS. Set LLM_VERIFY_SSL=true or LLM_CA_BUNDLE=<internal CA pem>.")
    if not getattr(settings, "llm_ca_bundle", "") and (
        getattr(settings, "embedding_verify_ssl", None) is False
        or (
            getattr(settings, "embedding_verify_ssl", None) is None
            and not getattr(settings, "llm_verify_ssl", True)
            and getattr(settings, "embedding_provider", "bge_custom") != "openai_compatible"
        )
    ):
        problems.append("Embedding endpoint TLS verification is off (EMBEDDING_VERIFY_SSL / LLM_VERIFY_SSL).")
    if not getattr(settings, "guardrails_enabled", True):
        problems.append(
            "GUARDRAILS_ENABLED=false: input, retrieved-context and output guardrails are off, so prompt-"
            "injection screening, secret/personal-data redaction and the second authorization check on "
            "retrieved passages do not run. Leave it true in production."
        )
    admin_token = getattr(settings, "analytics_admin_token", "") or ""
    if admin_token and (len(admin_token) < minimum or _looks_like_placeholder(admin_token)):
        problems.append(
            f"ANALYTICS_ADMIN_TOKEN is set but weak (under {minimum} characters or a placeholder). It "
            "grants platform-wide read access with no account behind it; generate a long random value "
            "or leave it empty and use super_admin accounts."
        )
    return problems


def production_warnings(settings) -> list[str]:
    """Things that are legitimate in some deployments but silently weaken others, so
    production logs them at startup instead of refusing to boot."""
    warnings: list[str] = []
    if not str(getattr(settings, "trusted_proxies", "") or "").strip():
        warnings.append(
            "TRUSTED_PROXIES is empty: if this API runs behind a reverse proxy, every client appears "
            "as the proxy's address, so per-IP login throttling and rate limits become one shared bucket. "
            "List the proxy's address/CIDR."
        )
    if not getattr(settings, "rate_limit_enabled", False):
        warnings.append("RATE_LIMIT_ENABLED=false: the per-IP request limiter is off (per-user quotas still apply).")
    if not getattr(settings, "redis_url", ""):
        warnings.append(
            "REDIS_URL is unset: rate limits, job progress and stop flags are process-local, so they are "
            "only correct with a SINGLE worker. Run one worker, or set REDIS_URL."
        )
        try:
            workers = int(os.environ.get("WEB_CONCURRENCY") or os.environ.get("UVICORN_WORKERS") or 1)
        except ValueError:
            workers = 1
        if workers > 1:
            warnings.append(
                f"{workers} workers are configured without REDIS_URL and with SQLite/Chroma on local disk: "
                "limits, job state and cancellation will be inconsistent between workers. Use ONE worker "
                "(scale with replicas only after moving metadata and vectors to shared services)."
            )
    if getattr(settings, "answer_cache_enabled", False):
        if not getattr(settings, "redis_url", ""):
            warnings.append("ANSWER_CACHE_ENABLED=true but REDIS_URL is unset: there is no cache tier, so nothing is cached.")
        if str(getattr(settings, "workflow_backend", "linear")) != "langgraph":
            warnings.append(
                "ANSWER_CACHE_ENABLED=true has no effect with WORKFLOW_BACKEND=linear: the answer cache is wired into the "
                "LangGraph workflow only (the linear orchestrator streams its answer and is not connected to it)."
            )
        if not getattr(settings, "claim_verification_enabled", False):
            warnings.append(
                "ANSWER_CACHE_ENABLED=true without CLAIM_VERIFICATION_ENABLED: only verified answers are ever cached, "
                "so with verification off nothing is."
            )
    if str(getattr(settings, "guardrail_stream_policy", "provisional")) == "provisional":
        warnings.append(
            "GUARDRAIL_STREAM_POLICY=provisional: streamed answers are shown before their final output check "
            "(secrets are screened as they stream; anything else is corrected afterwards with a `replace` frame). "
            "Set it to `buffered` where an answer must never be displayed before it has passed every check."
        )
    if not getattr(settings, "claim_verification_enabled", False):
        warnings.append(
            "CLAIM_VERIFICATION_ENABLED=false: answers are not checked claim-by-claim against the sources, so "
            "none is marked verified (streamed answers say so). Enable it for tenants that need a verified-answer path."
        )
    if getattr(settings, "guardrail_semantic_classifier_enabled", False) is False:
        warnings.append(
            "GUARDRAIL_SEMANTIC_CLASSIFIER_ENABLED=false: prompt-injection detection is pattern-based only, which "
            "catches known phrasings and misses paraphrases (see docs/GUARDRAILS.md for the measured rate). "
            "Nothing in the platform's access control depends on it."
        )
    if not getattr(settings, "trace_redact", False):
        warnings.append(
            "TRACE_REDACT=false: traces store the exact prompt (document text included) for operators."
        )
    return warnings


def validate_production_settings(settings) -> None:
    """Called at startup. In production an unsafe configuration is a startup
    ERROR; in any other environment it is logged loudly and the app runs, so
    local development stays frictionless."""
    for w in production_warnings(settings) if _is_production(settings) else []:
        logger.warning("Production notice: %s", w)
    problems = production_problems(settings)
    if not problems:
        return
    if _is_production(settings):
        raise InsecureConfiguration(
            "Refusing to start in production:\n  - " + "\n  - ".join(problems)
        )
    for p in problems:
        logger.warning("Insecure setting (acceptable only outside production): %s", p)


# ─── Security headers ────────────────────────────────────────────────────────

# FastAPI's /docs and /redoc load scripts from a CDN, so a strict CSP would
# break them; every other response gets the locked-down policy.
_DOC_PATHS = ("/docs", "/redoc", "/openapi.json")


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, hsts: bool = False):
        super().__init__(app)
        self.hsts = hsts

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "no-referrer")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        h.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        if not request.url.path.startswith(_DOC_PATHS):
            h.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        # Only meaningful (and only honoured by browsers) over HTTPS.
        forwarded_https = request.headers.get("x-forwarded-proto", "").lower() == "https"
        if self.hsts and (request.url.scheme == "https" or forwarded_https):
            h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response


# ─── Request size ────────────────────────────────────────────────────────────

class RequestBodyLimitMiddleware:
    """Refuse oversized request bodies BEFORE the app reads them.

    FastAPI parses a multipart body (spooling every part to a temp file) before it
    resolves dependencies, so by the time `get_identity` answers 401 or
    `read_upload_capped` answers 413 the whole upload is already on disk: an
    unauthenticated caller could fill the temp volume with one request. This
    middleware sits in front of all of that.

      * a declared Content-Length over the limit is answered 413 immediately, and
        (at most a small, time-boxed amount of) the body is read, then the connection
        is closed;
      * a body with no/false Content-Length (chunked) is counted as it arrives and cut
        off with 413 the moment it crosses the limit. The cut-off is an HTTPException
        raised from `receive`: FastAPI turns ANY other exception during body parsing
        into a generic 400 ("error parsing the body"), but lets an HTTPException through.

    Limits: the single-upload cap for /api/upload, the bulk cap for /api/upload/bulk
    (a whole multi-file request), and a small JSON cap for everything else.
    A pure ASGI middleware (not BaseHTTPMiddleware) so it can wrap `receive`.
    """

    _SLACK = 1024 * 1024          # multipart framing and form fields on top of the file bytes
    _DRAIN_BYTES = 64 * 1024 * 1024  # before refusing, swallow this much of a still-arriving body...
    _DRAIN_IDLE_SECONDS = 0.5       # ...and stop as soon as no byte arrives for this long
    _DRAIN_SECONDS = 5.0            # ...for at most this long, so the client can read the 413

    def __init__(self, app, upload_bytes: int, bulk_bytes: int, json_bytes: int):
        self.app = app
        self.upload_bytes = upload_bytes
        self.bulk_bytes = bulk_bytes
        self.json_bytes = json_bytes

    def limit_for(self, path: str) -> int:
        trimmed = path.rstrip("/")
        if trimmed == "/api/upload":
            return self.upload_bytes + self._SLACK
        if trimmed == "/api/upload/bulk":
            return self.bulk_bytes + self._SLACK
        return self.json_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method", "GET") in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)

        limit = self.limit_for(scope.get("path", ""))
        declared = None
        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    declared = None
                break
        if declared is not None and declared > limit:
            return await self._reject(receive, send, limit)

        seen = 0
        message = f"Request body is larger than the {limit // (1024 * 1024)} MB limit for this endpoint."

        async def counted_receive():
            nonlocal seen
            event = await receive()
            if event["type"] == "http.request":
                seen += len(event.get("body", b""))
                if seen > limit:
                    from fastapi import HTTPException

                    raise HTTPException(status_code=413, detail=message)
            return event

        await self.app(scope, counted_receive, send)

    async def _reject(self, receive, send, limit: int) -> None:
        import asyncio
        import json
        import time

        # A client that is still writing its body has the connection reset under it, and
        # loses our answer, if we close with unread data (uvicorn closes the socket the moment
        # the response is complete). So swallow a bounded amount FIRST, then answer. An
        # ordinary client that overshot by a little sees the 413; one that declared 50 GB is
        # cut off at the budget (bytes are discarded, never buffered or written anywhere).
        deadline = time.monotonic() + self._DRAIN_SECONDS
        budget = self._DRAIN_BYTES
        try:
            while budget > 0 and time.monotonic() < deadline:
                # An idle client (declared a huge body, sent none) is not waited for.
                event = await asyncio.wait_for(
                    receive(), timeout=max(0.05, min(self._DRAIN_IDLE_SECONDS, deadline - time.monotonic())),
                )
                if event["type"] != "http.request":
                    break
                budget -= len(event.get("body", b""))
                if not event.get("more_body"):
                    break
        except Exception:  # noqa: BLE001 - best effort only (includes the timeout)
            pass
        body = json.dumps({
            "detail": f"Request body is larger than the {limit // (1024 * 1024)} MB limit for this endpoint.",
        }).encode()
        await send({
            "type": "http.response.start", "status": 413,
            "headers": [
                (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                (b"connection", b"close"),
            ],
        })
        await send({"type": "http.response.body", "body": body})


# ─── Client IP behind a proxy ────────────────────────────────────────────────

def _parse_networks(trusted: str) -> list:
    nets = []
    for raw in (trusted or "").split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            nets.append(ipaddress.ip_network(raw, strict=False))
        except ValueError:
            logger.warning("Ignoring invalid TRUSTED_PROXIES entry %r.", raw)
    return nets


def _in(nets: Iterable, ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in n for n in nets)


def client_ip(request: Request, trusted_proxies: str = "") -> str:
    """The client's address, honouring X-Forwarded-For ONLY from trusted proxies.

    With no trusted proxies configured the peer address is used and the header is
    ignored entirely: trusting it blindly would let any caller choose their own
    rate-limit bucket by sending a header. With them configured, the chain is
    walked from the right and the first address that is NOT a trusted proxy is the
    client, which is the only hop a client cannot forge.
    """
    peer = request.client.host if request.client else "unknown"
    nets = _parse_networks(trusted_proxies)
    if not nets or not _in(nets, peer):
        return peer
    chain = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    for hop in reversed(chain):
        if not _in(nets, hop):
            return hop
    return chain[0] if chain else peer


# ─── Uploads ─────────────────────────────────────────────────────────────────

def check_upload_name(filename: Optional[str]) -> str:
    """The file's name if its type is accepted, else 415."""
    name = (filename or "").strip()
    suffix = Path(name).suffix.lower()
    if not name or suffix not in ALLOWED_UPLOAD_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_UPLOAD_EXTENSIONS))
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Unsupported file type {suffix or '(none)'!r}. Allowed: {allowed}.",
        )
    return name


async def read_upload_capped(file: UploadFile, max_bytes: int, chunk: int = 1024 * 1024) -> bytes:
    """Read an upload without ever holding more than `max_bytes` (+1 chunk).

    Aborts with 413 as soon as the cap is crossed, so a hostile or accidental
    multi-gigabyte upload cannot exhaust memory the way `await file.read()` can."""
    parts: list[bytes] = []
    total = 0
    while True:
        block = await file.read(chunk)
        if not block:
            break
        total += len(block)
        if total > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"File is larger than the {max_bytes // (1024 * 1024)} MB upload limit.",
            )
        parts.append(block)
    return b"".join(parts)
