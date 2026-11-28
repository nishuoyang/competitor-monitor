"""传输层依赖：request id，以及后续阶段的鉴权 / 幂等键解析。

阶段 1 只装 request id——错误封套的 ``request_id`` 字段依赖它。鉴权
（``API_AUTH_ENABLED``）与 ``Idempotency-Key`` 解析分别在阶段 4 / 阶段 3
接入，这里不提前引入未使用的语义。

注意：本模块不 import ``api.errors``，否则 ``errors`` ↔ ``deps`` 会循环依赖。
需要抛错的地方由调用方（路由）负责。
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar

from fastapi import Request
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from service.approval_service import ApprovalService
from service.run_service import RunService

REQUEST_ID_HEADER = "X-Request-Id"
_MAX_INCOMING_LEN = 64

_request_id: ContextVar[str] = ContextVar("api_request_id", default="")


def get_run_service(request: Request) -> RunService:
    """从应用状态取出 run 服务（在 ``create_app`` 里构造并注入）。"""
    return request.app.state.run_service


def get_approval_service(request: Request) -> ApprovalService:
    return request.app.state.approval_service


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
