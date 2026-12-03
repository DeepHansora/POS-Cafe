"""Security utilities: bcrypt password hashing, JWT cookies, CSRF protection, and rate limiting."""

from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
import time
from typing import Any

import bcrypt
from fastapi import Response
from jose import JWTError, jwt

from app.core.config import get_settings

ACCESS_TOKEN_COOKIE = "access_token"
CSRF_COOKIE = "csrf_token"

PORTAL_COOKIE_CONFIG: dict[str, tuple[str, str]] = {
    "admin": ("admin_access_token", "/admin"),
    "cashier": ("cashier_access_token", "/pos"),
    "kitchen": ("kitchen_access_token", "/kitchen"),
}


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using bcrypt."""
    return bcrypt.hashpw(plain_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash."""
    if not plain_password or not password_hash:
        return False
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def create_access_token(
    employee_id: int,
    token_version: int,
    expires_minutes: int | None = None,
) -> str:
    """Create a signed HS256 JWT containing sub, ver, iat, and exp."""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    lifetime = expires_minutes if expires_minutes is not None else settings.ACCESS_TOKEN_EXPIRE_MINUTES
    expire = now + timedelta(minutes=lifetime)
    payload: dict[str, Any] = {
        "sub": str(employee_id),
        "ver": token_version,
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any] | None:
    """Decode and validate an HS256 JWT; return None if invalid or expired."""
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
        )
    except JWTError:
        return None

    if "sub" not in payload or "ver" not in payload:
        return None
    return payload


def is_secure_cookie_env() -> bool:
    """Return True outside local/dev environments so cookies require HTTPS in production."""
    return get_settings().APP_ENV.lower() not in {"development", "dev", "local", "test"}


def set_portal_auth_cookie(response: Response, portal: str, token: str) -> None:
    """Attach an HTTP-only JWT cookie scoped to the specified portal's URL path."""
    settings = get_settings()
    cookie_name, cookie_path = PORTAL_COOKIE_CONFIG[portal]
    response.set_cookie(
        key=cookie_name,
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_secure_cookie_env(),
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        path=cookie_path,
    )


def clear_portal_auth_cookie(response: Response, portal: str) -> None:
    """Remove only the specified portal's JWT authentication cookie."""
    cookie_name, cookie_path = PORTAL_COOKIE_CONFIG[portal]
    response.delete_cookie(
        key=cookie_name,
        httponly=True,
        samesite="lax",
        secure=is_secure_cookie_env(),
        path=cookie_path,
    )


def set_auth_cookie(response: Response, token: str) -> None:
    """Attach the fallback HTTP-only JWT cookie to the response."""
    settings = get_settings()
    response.set_cookie(
        key=ACCESS_TOKEN_COOKIE,
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_secure_cookie_env(),
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        path="/",
    )


def clear_auth_cookie(response: Response) -> None:
    """Remove the fallback JWT authentication cookie."""
    response.delete_cookie(
        key=ACCESS_TOKEN_COOKIE,
        httponly=True,
        samesite="lax",
        secure=is_secure_cookie_env(),
        path="/",
    )


def _sign_csrf_nonce(nonce: str) -> str:
    settings = get_settings()
    sig = hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        nonce.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{nonce}.{sig}"


def generate_csrf_token() -> str:
    """Generate an HMAC-signed CSRF token."""
    return _sign_csrf_nonce(secrets.token_urlsafe(24))


def verify_csrf_signature(token: str) -> bool:
    """Verify that a CSRF token has a valid HMAC signature."""
    if not token or "." not in token:
        return False
    nonce, sig = token.split(".", 1)
    expected = _sign_csrf_nonce(nonce)
    return hmac.compare_digest(token, expected)


def validate_csrf_tokens(cookie_token: str | None, form_token: str | None) -> bool:
    """Validate double-submit CSRF tokens and their HMAC signature."""
    if not cookie_token or not form_token:
        return False
    if not hmac.compare_digest(cookie_token, form_token):
        return False
    return verify_csrf_signature(cookie_token)


def set_csrf_cookie(response: Response, token: str) -> None:
    """Attach the signed CSRF cookie to the response."""
    response.set_cookie(
        key=CSRF_COOKIE,
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_secure_cookie_env(),
        path="/",
    )


class LoginRateLimiter:
    """Lightweight in-memory sliding-window rate limiter for failed login attempts."""

    def __init__(self) -> None:
        self._attempts: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, key: str, now: float, window_seconds: int) -> deque[float]:
        bucket = self._attempts[key]
        cutoff = now - window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        return bucket

    def _keys(self, ip: str, identifier: str) -> tuple[str, str]:
        normalized = identifier.strip().lower()
        return f"ip:{ip}", f"user:{normalized}"

    def is_blocked(self, ip: str, identifier: str) -> bool:
        """Return True if either IP or username exceeded max failed attempts."""
        settings = get_settings()
        now = time.monotonic()
        for key in self._keys(ip, identifier):
            bucket = self._prune(key, now, settings.LOGIN_RATE_LIMIT_WINDOW_SECONDS)
            if len(bucket) >= settings.LOGIN_RATE_LIMIT_MAX_ATTEMPTS:
                return True
        return False

    def record_failure(self, ip: str, identifier: str) -> None:
        """Record a failed login attempt for both IP and username."""
        settings = get_settings()
        now = time.monotonic()
        for key in self._keys(ip, identifier):
            bucket = self._prune(key, now, settings.LOGIN_RATE_LIMIT_WINDOW_SECONDS)
            bucket.append(now)

    def reset(self, ip: str, identifier: str) -> None:
        """Clear failed attempt counters after a successful login."""
        for key in self._keys(ip, identifier):
            self._attempts.pop(key, None)

    def clear_all(self) -> None:
        """Reset all rate-limit state (useful in tests)."""
        self._attempts.clear()


login_rate_limiter = LoginRateLimiter()
