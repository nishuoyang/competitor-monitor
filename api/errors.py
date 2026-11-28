"""统一错误封套与错误码（api-spec 6.4）。

路由里只 ``raise ApiError(...)``，不要写 ``HTTPException("中文字符串")``。
所有 4xx / 5xx 共用同一个响应形状::

    {"error": {"code": "...", "message": "...",
               "request_id": "...", "details": {...}}}

约束：``INTERNAL`` 只回一句通用文案，绝不把内部路径、SQL 或堆栈写进响应体。
框架级的路由不匹配（404/405）保持 FastAPI 默认形状——它不在本规格的错误码
表里，为它发明一个 code 反而会让契约漂移；``/v1`` 内的所有失败必须走
``ApiError``。
"""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from api.schemas import ErrorDetail, ErrorResponse

logger = logging.getLogger(__name__)


def _current_or_new_request_id() -> str:
    """延迟导入 request id 工具：``deps`` 需要 ``ApiError``，模块级导入会成环。"""
    from api.deps import current_request_id, new_request_id

    return current_request_id() or new_request_id()


class ErrorCode(StrEnum):
    """api-spec 6.4 的错误码表，一个不多一个不少。"""

    INVALID_ARGUMENT = "INVALID_ARGUMENT"
    UNAUTHORIZED = "UNAUTHORIZED"
    PRODUCT_NOT_FOUND = "PRODUCT_NOT_FOUND"
    RUN_NOT_FOUND = "RUN_NOT_FOUND"
    REPORT_NOT_FOUND = "REPORT_NOT_FOUND"
    RUN_NOT_CANCELLABLE = "RUN_NOT_CANCELLABLE"
    APPROVAL_NOT_FOUND = "APPROVAL_NOT_FOUND"
    APPROVAL_ALREADY_DECIDED = "APPROVAL_ALREADY_DECIDED"
    APPROVAL_EXPIRED = "APPROVAL_EXPIRED"
    RATE_LIMITED = "RATE_LIMITED"
    QUEUE_FULL = "QUEUE_FULL"
    INTERNAL = "INTERNAL"


_DEFAULT_STATUS: dict[ErrorCode, int] = {
    ErrorCode.INVALID_ARGUMENT: 400,
    ErrorCode.UNAUTHORIZED: 401,
    ErrorCode.PRODUCT_NOT_FOUND: 404,
    ErrorCode.RUN_NOT_FOUND: 404,
    ErrorCode.REPORT_NOT_FOUND: 404,
    ErrorCode.RUN_NOT_CANCELLABLE: 409,
    ErrorCode.APPROVAL_NOT_FOUND: 404,
    ErrorCode.APPROVAL_ALREADY_DECIDED: 409,
    ErrorCode.APPROVAL_EXPIRED: 410,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.QUEUE_FULL: 429,
    ErrorCode.INTERNAL: 500,
}


class ApiError(Exception):
    """带错误码的领域异常；由 ``register_exception_handlers`` 渲染成封套。"""

    def __init__(
        self,
        code: ErrorCode | str,
        message: str,
        *,
        status: int | None = None,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.code = ErrorCode(code)
        self.message = message
        self.status = status if status is not None else _DEFAULT_STATUS[self.code]
        self.details = details
        self.headers = dict(headers or {})
        super().__init__(message)

    def to_response(self, request_id: str | None = None) -> JSONResponse:
        rid = request_id or _current_or_new_request_id()
        payload = ErrorResponse(
            error=ErrorDetail(
                code=str(self.code),
                message=self.message,
                request_id=rid,
                details=self.details,
            )
        )
        return JSONResponse(
            status_code=self.status,
            content=payload.model_dump(mode="json"),
            headers={**self.headers, "X-Request-Id": rid},
        )


def _request_id_for(request: Request) -> str:
    """优先取中间件写进 scope 的 id（500 时 contextvar 已重置）。"""
    state = request.scope.get("state") or {}
    return str(state.get("request_id") or "") or _current_or_new_request_id()


def _validation_details(exc: RequestValidationError) -> dict[str, Any]:
    """只保留定位信息与原因，丢弃 ``input``——避免把请求体原样回显。

    ``loc`` 里可能有整数下标（list 字段），统一转成字符串，便于客户端拼接。
    """
    errors = [
        {
            "loc": [str(part) for part in error.get("loc", ())],
            "msg": error.get("msg"),
            "type": error.get("type"),
        }
        for error in exc.errors()[:20]
    ]
    return {"errors": errors}


def register_exception_handlers(app: FastAPI) -> None:
    """把三类异常统一渲染成错误封套。"""

    @app.exception_handler(ApiError)
    async def _handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        request_id = _request_id_for(request)
        if exc.status >= 500:
            logger.error(
                "api_error request_id=%s code=%s path=%s",
                request_id, exc.code, request.url.path,
            )
        return exc.to_response(request_id)

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return ApiError(
            ErrorCode.INVALID_ARGUMENT,
            "请求参数校验失败",
            details=_validation_details(exc),
        ).to_response(_request_id_for(request))

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        # 堆栈只进日志；响应体保持通用文案。
        logger.exception(
            "unhandled api error request_id=%s path=%s type=%s",
            _request_id_for(request), request.url.path, type(exc).__name__,
        )
        return ApiError(ErrorCode.INTERNAL, "服务内部错误").to_response(
            _request_id_for(request)
        )
