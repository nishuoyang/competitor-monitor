"""P2-4: Web 管理台的本地 token 鉴权、CSRF 与限流。

设计取舍：本项目定位为绑定 127.0.0.1 的单机演示台，因此三项控制默认
**全部关闭**（本地演示零配置可跑）。需要把端口暴露到受信任网络时，设置
WEB_AUTH_ENABLED=1 + WEB_AUTH_TOKEN 即全部生效。绝不默认开放在公网上。

- token: X-Web-Token 头（或 cm_token cookie）
- CSRF: 双提交 cookie，写操作必须带 X-CSRF-Token 且与 cm_csrf cookie 一致
- 限流: 每客户端 IP 每分钟请求数上限，超限返回 429
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

import config

AUTH_HEADER = "X-Web-Token"
CSRF_HEADER = "X-CSRF-Token"
CSRF_COOKIE = "cm_csrf"
TOKEN_COOKIE = "cm_token"
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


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


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def install_security(app: FastAPI) -> RateLimiter:
    """Attach the optional guard middleware; returns the limiter for tests."""
    limiter = RateLimiter(config.WEB_RATE_LIMIT_PER_MINUTE)
    app.state.rate_limiter = limiter

    @app.middleware("http")
    async def security_guard(request: Request, call_next):
        if not config.WEB_AUTH_ENABLED:
            return await call_next(request)
        path = request.url.path
        # Static assets and the liveness probe stay reachable for ops.
        if path.startswith("/static/") or path == "/healthz":
            return await call_next(request)

        if not limiter.allow(_client_key(request)):
            return JSONResponse(
                {"detail": "请求过于频繁（429 rate limit）"}, status_code=429
            )

        token = request.headers.get(AUTH_HEADER) or request.cookies.get(TOKEN_COOKIE)
        if not config.WEB_AUTH_TOKEN or token != config.WEB_AUTH_TOKEN:
            return JSONResponse(
                {"detail": "缺少或错误的本地访问令牌（401）"}, status_code=401
            )

        if config.WEB_CSRF_ENABLED and request.method in WRITE_METHODS:
            header = request.headers.get(CSRF_HEADER, "")
            cookie = request.cookies.get(CSRF_COOKIE, "")
            if not header or not cookie or header != cookie:
                return JSONResponse(
                    {"detail": "CSRF 校验失败（403）"}, status_code=403
                )
        return await call_next(request)

    return limiter
