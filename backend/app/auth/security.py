"""
Password hashing and JWT encoding.

Two decisions worth stating, because both are easy to get subtly wrong:

1. bcrypt is used DIRECTLY rather than through passlib. The installed
   passlib 1.7.4 is broken against bcrypt 5.x (it reads the removed
   `bcrypt.__about__.__version__` and then raises on any password over 72
   bytes), so the extra layer buys nothing and costs a live failure mode.

2. Passwords are SHA-256 pre-hashed before bcrypt. bcrypt silently ignores
   input past 72 bytes, so a long passphrase would be truncated — two distinct
   passwords sharing a 72-byte prefix would verify against each other.
   Pre-hashing to a fixed 44-byte digest removes the limit entirely.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import bcrypt
from jose import JWTError, jwt

from app.core.logger import get_logger

logger = get_logger(__name__)


def new_user_id() -> str:
    return f"usr_{uuid.uuid4().hex[:16]}"


def _prehash(password: str) -> bytes:
    """Fixed-length digest of the password, so bcrypt's 72-byte cap can never
    silently truncate a long passphrase."""
    return base64.b64encode(hashlib.sha256(password.encode("utf-8")).digest())


def hash_password(password: str, rounds: int = 12) -> str:
    return bcrypt.hashpw(_prehash(password), bcrypt.gensalt(rounds=rounds)).decode("ascii")


_dummy_hashes: dict[int, str] = {}
_dummy_lock = threading.Lock()


def burn_password_check(password: str, rounds: int = 12) -> None:
    """Spend the same bcrypt time a real verification would.

    Called when the account does not exist. Without it an unknown email returns
    in microseconds while a known one takes ~0.3s, which lets anyone enumerate
    registered addresses by timing /login.
    """
    with _dummy_lock:
        hashed = _dummy_hashes.get(rounds)
        if hashed is None:
            hashed = hash_password(secrets.token_urlsafe(16), rounds)
            _dummy_hashes[rounds] = hashed
    verify_password(password, hashed)


# Passwords that pass a length check and are still in every attacker's first
# thousand guesses. Deliberately short: this is a speed bump, not a policy engine.
_COMMON_PASSWORDS = frozenset({
    "password", "password1", "password123", "passw0rd", "12345678", "123456789",
    "1234567890", "qwertyui", "qwerty123", "qwertyuiop", "iloveyou", "admin123",
    "administrator", "welcome1", "welcome123", "letmein1", "letmein123", "abc12345",
    "11111111", "00000000", "changeme", "changeme123", "p@ssw0rd", "p@ssword",
    "football", "monkey123", "dragon123", "master123", "login123", "test1234",
})


def password_problem(password: str, email: str = "", min_length: int = 8) -> Optional[str]:
    """Why a new password is unacceptable, or None. Never logs the password."""
    if len(password) < min_length:
        return f"Password must be at least {min_length} characters."
    if len(password) > 256:
        return "Password is too long."
    lowered = password.strip().lower()
    if lowered in _COMMON_PASSWORDS:
        return "That password is too common. Choose a less guessable one."
    if email and lowered in {email.lower(), email.lower().split("@")[0]}:
        return "Password must not be your email address."
    if len(set(password)) < 4:
        return "Password is too repetitive."
    return None


def verify_password(password: str, password_hash: str) -> bool:
    """Constant-time verify. Returns False on a malformed stored hash rather
    than raising, so a corrupted row cannot 500 the login endpoint."""
    try:
        return bcrypt.checkpw(_prehash(password), password_hash.encode("ascii"))
    except (ValueError, TypeError):
        logger.warning("Malformed password hash encountered during verification.")
        return False


# ─── JWT ─────────────────────────────────────────────────────────────────────

def create_access_token(
    user_id: str, secret: str, algorithm: str = "HS256",
    expire_minutes: int = 1440, extra_claims: Optional[dict[str, Any]] = None,
) -> str:
    """Sign a bearer token.

    Carries only `sub` (the public user_id), an expiry, and a token id. No email,
    no admin flag: authorization is re-read from the database on every request so
    revoking admin takes effect immediately rather than at token expiry.
    """
    now = datetime.now(timezone.utc)
    claims: dict[str, Any] = {
        "sub": user_id,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=expire_minutes)).timestamp()),
        "jti": uuid.uuid4().hex,
    }
    if extra_claims:
        claims.update(extra_claims)
    return jwt.encode(claims, secret, algorithm=algorithm)


def decode_access_token(
    token: str, secret: str, algorithm: str = "HS256"
) -> Optional[dict[str, Any]]:
    """Verify and decode. Returns None for any invalid/expired token.

    Never raises: this is called from telemetry middleware on every request,
    where a bad token must degrade to "anonymous", not fail the request.
    """
    if not token or not secret:
        return None
    try:
        return jwt.decode(token, secret, algorithms=[algorithm])
    except JWTError:
        return None


def bearer_token(authorization: Optional[str]) -> Optional[str]:
    """Extract the token from an `Authorization: Bearer <token>` header."""
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


# ─── Refresh tokens and CSRF ─────────────────────────────────────────────────

def new_refresh_token() -> str:
    """256 bits from the OS CSPRNG; opaque, so it carries nothing to forge."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_session_id() -> str:
    return uuid.uuid4().hex


def csrf_token_for(session_id: str, secret: str) -> str:
    """CSRF token bound to one session: HMAC(secret, session id).

    Double-submit alone can be defeated by a sibling subdomain planting its own
    cookie; because the expected value is recomputed server-side from the signed
    session id, a planted cookie/header pair that does not match the session is
    refused. Deterministic per session, so nothing extra is stored.
    """
    return hmac.new(secret.encode("utf-8"), f"csrf:{session_id}".encode("utf-8"), hashlib.sha256).hexdigest()


def csrf_matches(supplied: Optional[str], session_id: str, secret: str) -> bool:
    if not supplied or not secret or not session_id:
        return False
    # Bytes, not str: compare_digest raises TypeError on a non-ASCII str, and the
    # header is attacker-controlled, so that would turn a bad token into a 500.
    return hmac.compare_digest(
        supplied.encode("utf-8", "surrogatepass"), csrf_token_for(session_id, secret).encode("ascii"),
    )
