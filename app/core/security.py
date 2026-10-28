"""Password hashing and validated, short-lived API access tokens."""

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import secrets
from typing import Optional
import warnings

from dotenv import load_dotenv
import jwt
from jwt import InvalidTokenError
from passlib.context import CryptContext


load_dotenv(Path(__file__).resolve().parents[2] / ".env")

APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
if APP_ENV not in {"development", "test", "staging", "production"}:
    raise RuntimeError("APP_ENV must be development, test, staging, or production.")

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 30
TOKEN_ISSUER = "gramsevak"
TOKEN_AUDIENCE = "gramsevak-api"


def _signing_key(name: str) -> str:
    value = os.getenv(name, "").strip()
    placeholder = any(word in value.lower() for word in ("change-this", "change-me", "your-secret", "example", "replace-with"))
    if len(value.encode("utf-8")) >= 32 and len(set(value)) > 1 and not placeholder:
        return value
    if APP_ENV in {"staging", "production"}:
        raise RuntimeError(f"{name} must be an independent, randomly generated secret of at least 32 bytes.")
    warnings.warn(
        f"{name} is missing or unsuitable; using a temporary development signing key. "
        "Sessions will expire when this process restarts.",
        RuntimeWarning,
        stacklevel=2,
    )
    return secrets.token_urlsafe(48)


SECRET_KEY = _signing_key("SECRET_KEY")
ADMIN_SECRET_KEY = _signing_key("ADMIN_SECRET_KEY")
if secrets.compare_digest(SECRET_KEY.encode("utf-8"), ADMIN_SECRET_KEY.encode("utf-8")):
    if APP_ENV in {"staging", "production"}:
        raise RuntimeError("SECRET_KEY and ADMIN_SECRET_KEY must be independent secrets.")
    warnings.warn("Using a separate temporary development admin signing key.", RuntimeWarning, stacklevel=1)
    ADMIN_SECRET_KEY = secrets.token_urlsafe(48)

pwd_context = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None, is_admin: bool = False) -> str:
    """Issue a token bound to an immutable account ID and its session version."""
    subject = data.get("sub")
    version = data.get("ver")
    if not isinstance(subject, str) or not subject.isdigit() or int(subject) <= 0:
        raise ValueError("Access-token subject must be a positive user ID string.")
    if type(version) is not int or version < 0:
        raise ValueError("Access-token version must be a nonnegative integer.")
    now = datetime.now(timezone.utc)
    expires = now + (expires_delta if expires_delta is not None else timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    claims = {
        **data,
        "sub": subject,
        "ver": version,
        "iss": TOKEN_ISSUER,
        "aud": TOKEN_AUDIENCE,
        "iat": now,
        "nbf": now,
        "exp": expires,
        "jti": secrets.token_urlsafe(24),
        "is_admin": bool(is_admin),
    }
    return jwt.encode(claims, ADMIN_SECRET_KEY if is_admin else SECRET_KEY, algorithm=ALGORITHM)


def verify_token(token: str, is_admin: Optional[bool] = None) -> Optional[dict]:
    """Verify signatures and required claims; roles are rechecked in the database."""
    if not isinstance(token, str) or not token or len(token) > 8192:
        return None
    token_classes = (False, True) if is_admin is None else (is_admin,)
    for admin_class in token_classes:
        try:
            claims = jwt.decode(
                token,
                ADMIN_SECRET_KEY if admin_class else SECRET_KEY,
                algorithms=[ALGORITHM],
                audience=TOKEN_AUDIENCE,
                issuer=TOKEN_ISSUER,
                options={
                    "require": ["exp", "iat", "nbf", "sub", "aud", "iss", "jti"],
                },
            )
            subject = claims.get("sub")
            issued_at = claims.get("iat")
            expires_at = claims.get("exp")
            version = claims.get("ver")
            if (
                not isinstance(subject, str)
                or not subject.isdigit()
                or int(subject) <= 0
                or type(version) is not int
                or version < 0
                or type(issued_at) is not int
                or type(expires_at) is not int
                or type(claims.get("nbf")) is not int
                or issued_at > int(datetime.now(timezone.utc).timestamp())
                or expires_at <= issued_at
                or not isinstance(claims.get("jti"), str)
                or not claims["jti"]
                or claims.get("is_admin") is not admin_class
            ):
                continue
            return claims
        except (InvalidTokenError, ValueError, TypeError, OverflowError):
            continue
    return None
