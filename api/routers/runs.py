"""``/v1/runs``：异步巡检作业的提交、查询、列表、取消与事件流。

这一层只做协议转换：把 HTTP 请求翻成 ``RunService`` 调用，把服务层异常翻成
``ApiError``。任何 SQL、线程池或 agent 细节都不在这里出现。
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import StreamingResponse

from api.deps import get_run_service
from api.errors import ApiError, ErrorCode
from api.schemas import (
    ErrorResponse,
    RunApproval,
    RunCreateIn,
    RunLinks,
    RunListOut,
    RunMetrics,
    RunOut,
)
from api.sse import run_event_stream
from service.jobstore import RunStatus, request_fingerprint
from service.run_service import (
    IdempotencyConflict,
    ProductNotFound,
    QueueFull,
    RunNotCancellable,
    RunNotFound,
    RunService,
)

router = APIRouter(prefix="/v1", tags=["runs"])

_ERROR_RESPONSES = {
    400: {"model": ErrorResponse, "description": "参数校验失败或幂等键冲突"},
    404: {"model": ErrorResponse, "description": "run 或产品不存在"},
    409: {"model": ErrorResponse, "description": "状态冲突"},
    429: {"model": ErrorResponse, "description": "队列已满"},
}


def _idempotency_key(request: Request) -> str | None:
    """读取并校验 ``Idempotency-Key``；省略表示不做幂等（每次都是新 run）。"""
    raw = request.headers.get("Idempotency-Key")
    if raw is None:
        return None
    key = raw.strip()
    if not key or len(key) > 128:
        raise ApiError(
            ErrorCode.INVALID_ARGUMENT,
            "Idempotency-Key 必须是 1-128 个字符",
        )
    return key


def _to_out(service: RunService, record) -> RunOut:
    approval = service.approval_for(record)
    return RunOut(
        run_id=record.run_id,
        status=record.status,
        product_id=record.product_id,
        task=record.task,
        source=record.source,
        created_at=record.created_at,
        started_at=record.started_at,
        finished_at=record.finished_at,
        approval=(
            RunApproval(
                token=approval.token,
                expires_at=approval.expires_at,
                pending_alerts=approval.pending_alerts,
            )
            if approval is not None
            else None
        ),
        metrics=RunMetrics(
            tool_calls=record.tool_calls,
            prompt_tokens=record.prompt_tokens,
            completion_tokens=record.completion_tokens,
            latency_ms=record.latency_ms,
        ),
        error=record.error,
        links=RunLinks(
            self_=f"/v1/runs/{record.run_id}",
            events=f"/v1/runs/{record.run_id}/events",
        ),
    )


@router.post(
    "/runs",
    status_code=202,
    response_model=RunOut,
    summary="提交一次巡检（异步）",
    description=(
        "新建作业返回 202；带上相同的 Idempotency-Key 重放同一份请求体时"
        "返回 200 与同一个 run_id。"
    ),
    responses=_ERROR_RESPONSES,
)
def submit_run(
    payload: RunCreateIn, request: Request, response: Response
) -> RunOut:
    service = get_run_service(request)
    key = _idempotency_key(request)
    request_hash = (
        request_fingerprint(payload.model_dump(mode="json", exclude_none=True))
        if key
        else None
    )
    try:
        record, created = service.submit_once(
            product_id=payload.product_id,
            task=payload.task,
            hitl_policy=payload.hitl_policy.value if payload.hitl_policy else None,
            idempotency_key=key,
            request_hash=request_hash,
        )
    except ProductNotFound as exc:
        raise ApiError(
            ErrorCode.PRODUCT_NOT_FOUND,
            str(exc),
            details={"product_id": exc.product_id},
        ) from exc
    except QueueFull as exc:
        raise ApiError(
            ErrorCode.QUEUE_FULL,
            str(exc),
            headers={"Retry-After": "5"},
            details={"capacity": exc.capacity},
        ) from exc
    except IdempotencyConflict as exc:
        raise ApiError(
            ErrorCode.INVALID_ARGUMENT,
            str(exc),
            details={"idempotency_key": exc.key},
        ) from exc

    # 202 = 新作业；200 = 命中幂等键，回放先到者的 run
    response.status_code = 202 if created else 200
    response.headers["Location"] = f"/v1/runs/{record.run_id}"
    return _to_out(service, record)


@router.get(
    "/runs",
    response_model=RunListOut,
    summary="列出 run",
    responses={400: {"model": ErrorResponse}},
)
def list_runs(
    request: Request,
    status: RunStatus | None = None,
    product_id: str | None = None,
    limit: int = Query(20, ge=1, le=200),
) -> RunListOut:
    service = get_run_service(request)
    records = service.list(status=status, product_id=product_id, limit=limit)
    return RunListOut(items=[_to_out(service, r) for r in records], count=len(records))


@router.get(
    "/runs/{run_id}",
    response_model=RunOut,
    summary="查询 run 状态",
    responses={404: {"model": ErrorResponse}},
)
def get_run(run_id: str, request: Request) -> RunOut:
    service = get_run_service(request)
    try:
        record = service.get(run_id)
    except RunNotFound as exc:
        raise ApiError(
            ErrorCode.RUN_NOT_FOUND,
            str(exc),
            details={"run_id": run_id},
        ) from exc
    return _to_out(service, record)


@router.post(
    "/runs/{run_id}/cancel",
    status_code=202,
    response_model=RunOut,
    summary="取消 run（协作式）",
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)
def cancel_run(run_id: str, request: Request) -> RunOut:
    service = get_run_service(request)
    try:
        record = service.cancel(run_id)
    except RunNotFound as exc:
        raise ApiError(
            ErrorCode.RUN_NOT_FOUND, str(exc), details={"run_id": run_id}
        ) from exc
    except RunNotCancellable as exc:
        raise ApiError(
            ErrorCode.RUN_NOT_CANCELLABLE, str(exc), details={"run_id": run_id}
        ) from exc
    return _to_out(service, record)


@router.get(
    "/runs/{run_id}/events",
    summary="SSE 事件流（粗粒度）",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/event-stream": {}}},
        404: {"model": ErrorResponse},
    },
)
def stream_run_events(
    run_id: str,
    request: Request,
    last_event_id: str | None = Query(
        None, description="等价于 Last-Event-ID 头，便于浏览器 EventSource 续播"
    ),
) -> StreamingResponse:
    service = get_run_service(request)
    try:
        service.get(run_id)
    except RunNotFound as exc:
        raise ApiError(
            ErrorCode.RUN_NOT_FOUND, str(exc), details={"run_id": run_id}
        ) from exc

    cursor = request.headers.get("Last-Event-ID") or last_event_id
    return StreamingResponse(
        run_event_stream(service, run_id, cursor),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
