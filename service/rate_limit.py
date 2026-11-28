"""共享的滑动窗口限流器。

从 ``webapp/security.py`` 提出来：Web 控制台与 ``/v1`` 需要同一份实现，
而 ``api/`` 不允许反向 import ``webapp/``（分层方向是 api → service）。
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


class RateLimiter:
    """Thread-safe sliding-window limiter (per client key)."""

    def __init__(self, per_minute: int) -> None:
        self.per_minute = max(int(per_minute), 1)
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        moment = now if now is not None else time.monotonic()
        cutoff = moment - 60.0
        with self._lock:
            hits = self._hits[key]
            while hits and hits[0] < cutoff:
                hits.popleft()
            if len(hits) >= self.per_minute:
                return False
            hits.append(moment)
            return True
