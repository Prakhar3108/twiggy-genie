"""Passwords (scrypt) and bearer tokens (JWT). The same token works for the API and for /mcp."""
import base64
import hashlib
import hmac
import secrets
import time
from datetime import timedelta

import jwt
from sqlalchemy.orm import Session

from .config import get_settings
from .models import User, now

AUDIENCE = "twiggy"
_N, _R, _P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P)
    return f"{base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    salt, digest = (base64.b64decode(part) for part in stored.split("$"))
    return hmac.compare_digest(hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P), digest)


# Checked when the email is unknown, so both failures take the same time.
_DUMMY_HASH = hash_password(secrets.token_hex(8))


def authenticate(db: Session, email: str, password: str) -> User | None:
    user = db.query(User).filter_by(email=email.strip().lower()).one_or_none()
    ok = verify_password(password, user.password_hash if user else _DUMMY_HASH)
    return user if user and ok else None


def issue_token(user: User, days: float | None = None) -> str:
    s = get_settings()
    claims = {
        "sub": user.id,
        "aud": AUDIENCE,
        "ver": user.token_version,
        "iat": now(),
        "exp": now() + timedelta(days=days or s.token_days),
        "jti": secrets.token_hex(8),
    }
    return jwt.encode(claims, s.jwt_secret, algorithm="HS256")


def read_token(db: Session, token: str) -> tuple[User, int] | None:
    """Return the token's user and expiry, or None if it is invalid, expired or revoked."""
    try:
        claims = jwt.decode(token, get_settings().jwt_secret, algorithms=["HS256"], audience=AUDIENCE,
                            options={"require": ["sub", "exp", "ver"]})
    except jwt.PyJWTError:
        return None
    user = db.get(User, claims["sub"])
    if user is None or user.token_version != claims["ver"]:
        return None
    return user, claims["exp"]


class RateLimiter:
    """Fixed window per key. In memory on purpose: one small service, no Redis to run."""

    def __init__(self, limit: int, seconds: int):
        self.limit, self.seconds, self.hits = limit, seconds, {}

    def allow(self, key: str) -> bool:
        window = int(time.time() // self.seconds)
        if len(self.hits) > 10_000:
            self.hits = {k: v for k, v in self.hits.items() if v[0] == window}
        start, count = self.hits.get(key, (window, 0))
        count = count + 1 if start == window else 1
        self.hits[key] = (window, count)
        return count <= self.limit
