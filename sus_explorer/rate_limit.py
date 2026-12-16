"""Process-wide limit on questions: each one may cost a model call and a data scan.

It bounds what one instance does per minute. It is not access control: exposing the
application still requires an authenticating reverse proxy.
"""
from __future__ import annotations

import os
import threading
import time
from collections import deque

_recent: deque[float] = deque()
_lock = threading.Lock()


def allow_query(*, now: float | None = None) -> bool:
    """Count one question; ``False`` when the last minute is already full."""
    limit = int(os.getenv("SUS_MAX_QUERIES_PER_MINUTE", "20"))
    if limit <= 0:
        return True
    moment = time.monotonic() if now is None else now
    with _lock:
        while _recent and moment - _recent[0] >= 60:
            _recent.popleft()
        if len(_recent) >= limit:
            return False
        _recent.append(moment)
        return True
