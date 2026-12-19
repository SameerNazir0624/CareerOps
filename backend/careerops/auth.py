"""Single-owner password gate for deployments that protect private records."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from collections import defaultdict, deque

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

bearer = HTTPBearer(auto_error=False)
_login_attempts: dict[str, deque[float]] = defaultdict(deque)
_development_secret = secrets.token_urlsafe(48)


def production_mode() -> bool:
    return os.environ.get("CAREEROPS_ENV", "development").lower() == "production"


def validate_auth_config() -> None:
    if production_mode():
        if not os.environ.get("CAREEROPS_ACCESS_PASSWORD_HASH"):
            raise RuntimeError("Production requires CAREEROPS_ACCESS_PASSWORD_HASH.")
        secret = os.environ.get("CAREEROPS_SESSION_SECRET", "")
        if len(secret) < 32:
            raise RuntimeError("Production requires CAREEROPS_SESSION_SECRET with at least 32 characters.")
        url = os.environ.get("DATABASE_URL", "")
        if not url.startswith(("postgres://", "postgresql://", "postgresql+psycopg://")):
            raise RuntimeError("Production requires DATABASE_URL to point to PostgreSQL; SQLite is not persistent on free hosting.")
        if not os.environ.get("CAREEROPS_CORS_ORIGINS", "").strip():
            raise RuntimeError("Production requires CAREEROPS_CORS_ORIGINS with the exact frontend origin.")


def make_password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def _password_matches(password: str) -> bool:
    encoded = os.environ.get("CAREEROPS_ACCESS_PASSWORD_HASH", "")
    try:
        method, salt_hex, expected_hex = encoded.split("$", 2)
        if method != "scrypt":
            return False
        candidate = make_password_hash(password, bytes.fromhex(salt_hex)).split("$", 2)[2]
        return hmac.compare_digest(candidate, expected_hex)
    except (ValueError, TypeError):
        return False


def _serializer() -> URLSafeTimedSerializer:
    secret = os.environ.get("CAREEROPS_SESSION_SECRET")
    if not secret:
        if production_mode():
            raise RuntimeError("CAREEROPS_SESSION_SECRET is required in production.")
        secret = _development_secret
    return URLSafeTimedSerializer(secret, salt="careerops-access-v1")


def issue_session() -> str:
    return _serializer().dumps({"sub": "owner"})


def valid_session(token: str) -> bool:
    try:
        value = _serializer().loads(token, max_age=12 * 60 * 60)
        return value.get("sub") == "owner"
    except (BadSignature, SignatureExpired, AttributeError):
        return False


def check_login_limit(request: Request) -> None:
    now = time.monotonic()
    attempts = _login_attempts[request.client.host if request.client else "unknown"]
    while attempts and now - attempts[0] > 15 * 60:
        attempts.popleft()
    if len(attempts) >= 8:
        raise HTTPException(429, "Too many login attempts. Try again later.")
    attempts.append(now)


async def require_access(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> str:
    # Dependency injection supplies credentials when used as Depends(require_access).
    if not production_mode() and not os.environ.get("CAREEROPS_ACCESS_PASSWORD_HASH"):
        return "local-development"
    if credentials is None or credentials.scheme.lower() != "bearer" or not valid_session(credentials.credentials):
        raise HTTPException(401, "CareerOps login required", headers={"WWW-Authenticate": "Bearer"})
    return "owner"
