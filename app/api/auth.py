"""Single-user auth (HLD §9.1, §12): password login, signed HttpOnly session cookie.

The cookie value is ``<expiry epoch>.<HMAC-SHA256(expiry)>`` keyed with TP_API_SECRET. SameSite=Strict
keeps it off cross-site requests, which also covers CSRF for the state-changing endpoints.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from collections import deque

COOKIE = "tp_session"


def sign(expiry: int, secret: str) -> str:
    mac = hmac.new(secret.encode(), str(expiry).encode(), hashlib.sha256).hexdigest()
    return f"{expiry}.{mac}"


def verify(value: str | None, secret: str, now: float | None = None) -> bool:
    if not value or not secret or "." not in value:
        return False
    exp_s, _, _ = value.partition(".")
    if not exp_s.isdigit():
        return False
    if not hmac.compare_digest(sign(int(exp_s), secret), value):
        return False
    return int(exp_s) > (now if now is not None else time.time())


def check_password(given: str, expected: str) -> bool:
    return bool(expected) and hmac.compare_digest(given.encode(), expected.encode())


class LoginThrottle:
    """At most ``max_failures`` failed logins per ``window_s``; then 429 until the window passes."""

    def __init__(self, max_failures: int = 5, window_s: float = 300):
        self._max = max_failures
        self._window = window_s
        self._fails: deque[float] = deque()

    def _trim(self, now: float) -> None:
        while self._fails and now - self._fails[0] > self._window:
            self._fails.popleft()

    def blocked(self, now: float | None = None) -> bool:
        now = now if now is not None else time.monotonic()
        self._trim(now)
        return len(self._fails) >= self._max

    def failed(self, now: float | None = None) -> None:
        self._fails.append(now if now is not None else time.monotonic())
