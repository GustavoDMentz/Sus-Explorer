"""Limits on questions: each one may cost a model call and a data scan.

Two sliding one-minute windows: one for the whole process and one per user. They bound
what one instance does; access control is done by the login (sus_explorer.auth).
"""
from __future__ import annotations

import os
import threading
import time
from collections import deque

_windows: dict[str, deque[float]] = {}
_lock = threading.Lock()


def _take(key: str, limit: int, moment: float) -> bool:
    window = _windows.setdefault(key, deque())
    while window and moment - window[0] >= 60:
        window.popleft()
    return limit <= 0 or len(window) < limit


def allow_query(user: str = "local", *, now: float | None = None) -> bool:
    """Count one question; ``False`` when the global or the user's minute is full."""
    moment = time.monotonic() if now is None else now
    total = int(os.getenv("SUS_MAX_QUERIES_PER_MINUTE", "20"))
    personal = int(os.getenv("SUS_MAX_QUERIES_PER_USER_PER_MINUTE", "10"))
    with _lock:
        if not (_take("*", total, moment) and _take("user:" + user, personal, moment)):
            return False
        for key in ("*", "user:" + user):
            _windows[key].append(moment)
        if len(_windows) > 10_000:  # forget idle users
            for key in [k for k, w in _windows.items() if not w or moment - w[-1] >= 60]:
                del _windows[key]
        return True
