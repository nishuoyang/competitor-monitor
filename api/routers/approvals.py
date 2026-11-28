"""``/v1/approvals``：待决策列表、详情与决策（api-spec 5.2 / 6.2）。

复用 ``hitl_pending`` 与 ``PendingRegistry``，只换入口：决策走
``PendingRegistry.decide(decided_by="api")``，超时仍由 registry 的循环负责，
``alert_decisions`` 的留痕语义不变。

token 是 32 位十六进制，不含 ``/``，所以这里可以安全地用路径参数——与
``product_id`` 的情况不同。
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from api.deps import get_approval_service
from api.errors import ApiError, ErrorCode
from api.schemas import (
    ApprovalAlert,
    ApprovalDecisionIn,
    ApprovalDecisionOut,
    ApprovalImpact,
    ApprovalListOut,
    ApprovalOut,
    ApprovalStatus,
    ErrorResponse,
)
from service.approval_service import (
    ApprovalAlreadyDecided,
    ApprovalExpired,
    ApprovalNotFound,
    ApprovalView,
)

router = APIRouter(prefix="/v1", tags=["approvals"])


def _to_out(view: ApprovalView) -> ApprovalOut:
    return ApprovalOut(
        token=view.token,
        task=view.task,
        product_id=view.product_id,
        status=ApprovalStatus(view.status),
        created_at=view.created_at,
        expires_at=view.expires_at,
        seconds_remaining=view.seconds_remaining,
        timeout_minutes=view.timeout_minutes,
        timeout_consequence=view.timeout_consequence,
        restored=view.restored,
        alerts=[
            ApprovalAlert(
                alert_id=alert.get("alert_id"),
                product_id=alert.get("product_id"),
                alert_type=alert.get("alert_type"),
                severity=alert.get("severity") or "unknown",
                detail=alert.get("detail") or "",
                escalated=bool(alert.get("escalated")),
            )
            for alert in view.alerts
        ],
        impact=ApprovalImpact(**view.impact),
    )


def _translate(exc: Exception) -> ApiError:
    if isinstance(exc, ApprovalAlreadyDecided):
        return ApiError(
            ErrorCode.APPROVAL_ALREADY_DECIDED,
            str(exc),
            details={"token": exc.token},
        )
    if isinstance(exc, ApprovalExpired):
        return ApiError(
            ErrorCode.APPROVAL_EXPIRED, str(exc), details={"token": exc.token}
        )
    if isinstance(exc, ApprovalNotFound):
        return ApiError(
            ErrorCode.APPROVAL_NOT_FOUND, str(exc), details={"token": exc.token}
        )
    raise exc


@router.get(
    "/approvals",
    response_model=ApprovalListOut,
    summary="待决策列表",
)
def list_approvals(request: Request) -> ApprovalListOut:
    views = get_approval_service(request).list_pending()
    return ApprovalListOut(items=[_to_out(v) for v in views], count=len(views))


@router.get(
    "/approvals/{token}",
    response_model=ApprovalOut,
    summary="单个待决策详情",
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)
def get_approval(token: str, request: Request) -> ApprovalOut:
    service = get_approval_service(request)
    try:
        return _to_out(service.get(token))
    except (ApprovalNotFound, ApprovalAlreadyDecided, ApprovalExpired) as exc:
        raise _translate(exc) from exc


@router.post(
    "/approvals/{token}",
    response_model=ApprovalDecisionOut,
    summary="提交决策",
    responses={
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
        410: {"model": ErrorResponse},
    },
)
def decide_approval(
    token: str, payload: ApprovalDecisionIn, request: Request
) -> ApprovalDecisionOut:
    service = get_approval_service(request)
    try:
        result = service.decide(
            token,
            payload.decision,
            alert_ids=payload.alert_ids,
            reason=payload.reason,
        )
    except (ApprovalNotFound, ApprovalAlreadyDecided, ApprovalExpired) as exc:
        raise _translate(exc) from exc
    return ApprovalDecisionOut(**result)
