# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""Access token, browser sessions and rate limiting for the local web app.

All state is in memory. A restart forgets sessions and rate-limit counters,
which is fine for a tool that runs on one machine for one person.
"""

from __future__ import annotations

import hmac
import secrets
import threading
import time
from collections import OrderedDict, deque

import config
import storage

SESSION_COOKIE = "lucent_session"
MAX_SESSIONS = 50


class SettingsError(RuntimeError):
    """The environment asks for something the app cannot do safely."""


def token_required() -> bool:
    return bool(config.ACCESS_TOKEN)


def validate_settings() -> None:
    """Fail at startup instead of running with a weak or broken setup."""
    token = config.ACCESS_TOKEN
    if token and len(token) < config.MIN_TOKEN_LENGTH:
        raise SettingsError(f"LUCENT_TOKEN must be at least {config.MIN_TOKEN_LENGTH} "
                            "characters long.")
    if token and token != token.strip():
        raise SettingsError("LUCENT_TOKEN must not start or end with whitespace.")
    if config.RATE_LIMIT_PER_MIN < 1 or config.LOGIN_LIMIT_PER_MIN < 1:
        raise SettingsError("Rate limits must be at least 1 request per minute.")
    try:
        storage.check_key()
    except storage.StorageError as e:
        raise SettingsError(str(e)) from e


def token_matches(candidate) -> bool:
    """Constant-time comparison against LUCENT_TOKEN. False if none is set."""
    expected = config.ACCESS_TOKEN
    if not expected or not isinstance(candidate, str) or not candidate:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def bearer_token(header_value: str | None):
    if not header_value:
        return None
    scheme, _, value = header_value.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


class Sessions:
    """Random session ids for the browser, valid for config.SESSION_HOURS."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._items: OrderedDict[str, float] = OrderedDict()

    def create(self) -> str:
        sid = secrets.token_urlsafe(32)
        expires = self._clock() + config.SESSION_HOURS * 3600
        with self._lock:
            self._items[sid] = expires
            while len(self._items) > MAX_SESSIONS:
                self._items.popitem(last=False)
        return sid

    def valid(self, sid) -> bool:
        if not sid or not isinstance(sid, str):
            return False
        with self._lock:
            expires = self._items.get(sid)
            if expires is None:
                return False
            if expires <= self._clock():
                del self._items[sid]
                return False
            return True

    def drop(self, sid) -> None:
        with self._lock:
            self._items.pop(sid, None)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


class RateLimiter:
    """Sliding window: at most `limit` hits per `window` seconds and key."""

    def __init__(self, limit, window: float = 60.0, clock=time.monotonic):
        self._limit = limit                 # int or a callable returning one
        self.window = window
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: dict[str, deque] = {}

    @property
    def limit(self) -> int:
        return int(self._limit() if callable(self._limit) else self._limit)

    def hit(self, key: str):
        """Record a request. None if allowed, else seconds until the next free slot."""
        now = self._clock()
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and q[0] <= now - self.window:
                q.popleft()
            if len(q) >= self.limit:
                return max(0.0, q[0] + self.window - now)
            q.append(now)
            if len(self._hits) > 1000:          # keys are tiny, but stay bounded
                for k in [k for k, v in self._hits.items() if not v]:
                    del self._hits[k]
            return None

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
