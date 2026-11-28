"""传输层依赖：request id，以及后续阶段的鉴权 / 幂等键解析。

阶段 1 只装 request id——错误封套的 ``request_id`` 字段依赖它。鉴权
（``API_AUTH_ENABLED``）与 ``Idempotency-Key`` 解析分别在阶段 4 / 阶段 3
接入，这里不提前引入未使用的语义。

注意：本模块不 import ``api.errors``，否则 ``errors`` ↔ ``deps`` 会循环依赖。
需要抛错的地方由调用方（路由）负责。
"""

from __future__ import annotations

import hmac
import uuid
from contextvars import ContextVar

from fastapi import Request
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

import config
from api.errors import ApiError, ErrorCode
from service.alert_service import AlertService
from service.approval_service import ApprovalService
from service.product_service import ProductService
from service.rate_limit import RateLimiter
from service.run_service import RunService

REQUEST_ID_HEADER = "X-Request-Id"
_MAX_INCOMING_LEN = 64

_request_id: ContextVar[str] = ContextVar("api_request_id", default="")


def get_run_service(request: Request) -> RunService:
    """从应用状态取出 run 服务（在 ``create_app`` 里构造并注入）。"""
    return request.app.state.run_service


def get_approval_service(request: Request) -> ApprovalService:
    return request.app.state.approval_service


def get_product_service(request: Request) -> ProductService:
    return request.app.state.product_service


def get_alert_service(request: Request) -> AlertService:
    return request.app.state.alert_service


# --- /v1 鉴权与限流（api-spec 6.5） ----------------------------------------

def configured_api_keys() -> list[str]:
    return [key.strip() for key in config.API_KEYS.split(",") if key.strip()]


def presented_api_key(headers: Headers) -> str:
    """``X-API-Key`` 优先；否则接受 ``Authorization: Bearer <key>``。"""
    direct = headers.get("X-API-Key")
    if direct:
        return direct.strip()
    authorization = headers.get("Authorization", "")
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() == "bearer":
        return value.strip()
    return ""


def key_matches(presented: str, keys: list[str]) -> bool:
    """逐个比较且不短路——避免通过响应时间推断哪一段前缀命中了 key。"""
    matched = False
    for key in keys:
        matched |= hmac.compare_digest(presented, key)
    return bool(presented) and matched


def require_api_key(request: Request) -> None:
    """``/v1`` 的鉴权依赖。

    默认开启；没配 ``API_KEYS`` 时失败关闭（401），而不是默默放行。要关闭
    必须显式设置 ``API_AUTH_ENABLED=0``——这个选择写进了 config 注释。
    """
    if not config.API_AUTH_ENABLED:
        return
    keys = configured_api_keys()
    if not keys:
        raise ApiError(
            ErrorCode.UNAUTHORIZED,
            "服务端未配置 API_KEYS，/v1 拒绝所有请求",
        )
    if not key_matches(presented_api_key(request.headers), keys):
        raise ApiError(
            ErrorCode.UNAUTHORIZED,
            "缺少或错误的 API Key",
            headers={"WWW-Authenticate": "Bearer"},
        )


def enforce_rate_limit(request: Request) -> None:
    """按客户端 IP 限流；超限抛 429，带 ``Retry-After``。"""
    limiter: RateLimiter | None = getattr(
        request.app.state, "api_rate_limiter", None
    )
    if limiter is None:
        return
    client = request.client.host if request.client else "unknown"
    if not limiter.allow(client):
        raise ApiError(
            ErrorCode.RATE_LIMITED,
            "请求过于频繁",
            headers={"Retry-After": "60"},
        )


def new_request_id() -> str:
    """8 位十六进制，与 api-spec 示例（``5f2c8a91``）长度一致。"""
    return uuid.uuid4().hex[:8]


def current_request_id() -> str:
    """当前请求的 id；在请求上下文之外返回空串。"""
    return _request_id.get()


def _sanitize(value: str) -> str:
    """只保留字母数字与 ``-_``，防止任意内容写进日志与响应头。"""
    cleaned = "".join(ch for ch in value.strip() if ch.isalnum() or ch in "-_")
    return cleaned[:_MAX_INCOMING_LEN]


class RequestIdMiddleware:
    """给每个 HTTP 请求分配 request id，并回写到响应头。

    客户端传入的 ``X-Request-Id`` 会被沿用（便于跨服务串联），但先做清洗；
    请求进入路由前后通过 contextvar 暴露给错误封套与日志。
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = Headers(scope=scope).get(REQUEST_ID_HEADER, "")
        request_id = _sanitize(incoming) or new_request_id()
        token = _request_id.set(request_id)
        # 500 由 ServerErrorMiddleware 在用户中间件之外渲染，那时 contextvar
        # 已随 finally 重置；把 id 挂到 scope 上，异常处理器仍能读到同一个值。
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_header(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_header)
        finally:
            _request_id.reset(token)
