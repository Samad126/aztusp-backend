"""Sliding-window rate limits kept in memory.

The API runs as one uvicorn process, so a counter in memory is enough; with several workers each would count on its own
(the limits would then be per worker). nginx limits the request rate in front of this, see deploy/nginx.
"""

import threading
import time
from collections import deque

from fastapi import Depends, HTTPException, Request

from ..db import User
from .deps import current_user

MAX_KEYS = 20_000


class SlidingWindow:
    """At most `limit` events per key in the last `seconds`."""

    def __init__(self, limit: int, seconds: float):
        self.limit = limit
        self.seconds = seconds
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _trim(self, key: str, now: float) -> deque[float]:
        events = self._events.get(key)
        if events is None:
            return deque()
        while events and events[0] <= now - self.seconds:
            events.popleft()
        if not events:
            del self._events[key]
        return events

    def wait(self, key: str) -> int:
        """Seconds until `key` may act again; 0 when it may now."""
        with self._lock:
            now = time.monotonic()
            events = self._trim(key, now)
            if len(events) < self.limit:
                return 0
            return max(1, int(events[0] + self.seconds - now) + 1)

    def hit(self, key: str) -> None:
        with self._lock:
            now = time.monotonic()
            events = self._trim(key, now)
            if not events and len(self._events) >= MAX_KEYS:
                # Drop the oldest key so a flood of different keys cannot grow the memory without end.
                self._events.pop(next(iter(self._events)), None)
            events.append(now)
            self._events[key] = events

    def clear(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._events.clear()
            else:
                self._events.pop(key, None)


def too_many(seconds: int) -> HTTPException:
    return HTTPException(status_code=429, detail="Too many requests, try again later", headers={"Retry-After": str(seconds)})


def client_ip(request: Request) -> str:
    """The caller's address. nginx sets X-Real-IP from the connection and the API port is published on localhost only,
    so the header cannot be forged from outside; a direct connection (tests, local runs) falls back to the socket."""
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "unknown")


# Wrong-password logins. Per account, so one account cannot be guessed at, and per address, so one source cannot try many.
FAILED_BY_USERNAME = SlidingWindow(limit=5, seconds=15 * 60)
FAILED_BY_IP = SlidingWindow(limit=30, seconds=15 * 60)

# The calls that read many pages of the university site (or Telegram) for each request.
HEAVY_BY_USER = SlidingWindow(limit=12, seconds=60)


def limit_heavy(user: User = Depends(current_user)) -> None:
    """Dependency for the slow endpoints: grades and the timetable are cached by the frontend, so a few a minute are plenty."""
    key = str(user.id)
    seconds = HEAVY_BY_USER.wait(key)
    if seconds:
        raise too_many(seconds)
    HEAVY_BY_USER.hit(key)


def reset_all() -> None:
    for window in (FAILED_BY_USERNAME, FAILED_BY_IP, HEAVY_BY_USER):
        window.clear()
