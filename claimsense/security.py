"""Passwords, session tokens, throttling and HTTP security headers."""
from __future__ import annotations

import hashlib
import re
import secrets
import threading
import time
from collections import defaultdict, deque

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHash, VerificationError, VerifyMismatchError

_ph = PasswordHasher()
_DUMMY_HASH = _ph.hash("timing-equaliser-not-a-real-password")

SESSION_COOKIE = "cs_session"
MAX_FAILED_LOGINS = 5
LOCK_MINUTES = 15

COMMON = {"password", "password1", "password123", "qwerty123", "welcome123", "admin123", "letmein123",
          "changeme", "change-me", "iloveyou", "12345678", "123456789", "1234567890"}


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(hashed: str | None, password: str) -> bool:
    try:
        return _ph.verify(hashed or _DUMMY_HASH, password) and hashed is not None
    except (VerifyMismatchError, VerificationError, InvalidHash):
        return False


def needs_rehash(hashed: str) -> bool:
    try:
        return _ph.check_needs_rehash(hashed)
    except InvalidHash:
        return True


def password_problems(password: str, email: str = "") -> list[str]:
    problems = []
    if len(password) < 10:
        problems.append("at least 10 characters")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        problems.append("both letters and numbers")
    if password.lower() in COMMON or (email and email.split("@")[0].lower() in password.lower()):
        problems.append("not a common password or your email name")
    return problems


def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class RateLimiter:
    """Request throttling.

    With Redis (CACHE_BACKEND=redis) the counters are shared by every process and replica: a fixed window per key
    (INCR + EXPIRE, two round trips). Without Redis it is a sliding window in this process's memory, which is exact
    for a single process. If Redis is briefly unreachable we let the request through rather than lock everyone out.
    """

    def __init__(self, redis=None, prefix: str = ""):
        self.redis, self.prefix = redis, prefix          # prefix keeps companies' counters apart
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, window_s: float) -> bool:
        if self.redis is not None:
            bucket = f"{self.prefix}rl:{key}:{int(time.time() // window_s)}"
            try:
                pipe = self.redis.pipeline()
                pipe.incr(bucket)
                pipe.expire(bucket, int(window_s) + 1)
                count = pipe.execute()[0]
                return int(count) <= limit
            except Exception:  # noqa: BLE001  (fail open on a cache outage; sign-in lockout still applies)
                return True
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] > window_s:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            if len(self._hits) > 50_000:                 # forget idle keys so memory stays bounded
                for k in [k for k, v in self._hits.items() if not v or now - v[-1] > 3600][:10_000]:
                    self._hits.pop(k, None)
            return True


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
                                "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"),
}
