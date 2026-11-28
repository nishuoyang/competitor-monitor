"""``/v1/alerts``：跨 run 检索告警（api-spec 5.3）。

通知明细由 ``query_alerts`` 一次批量 ``IN`` 查询带回，不做 N+1。
结果上限沿用存储层的 200 条——规格没有分页参数，先不发明 cursor。
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request

from api.deps import get_alert_service
from api.errors import ErrorResponse
from api.schemas import AlertListOut, AlertNotificationOut, AlertOut

router = APIRouter(prefix="/v1", tags=["alerts"])


def _to_out(row: dict) -> AlertOut:
    return AlertOut(
        alert_id=row["id"],
        product_id=row["product_id"],
        alert_type=row["alert_type"],
        severity=row["severity"],
        detail=row["detail"],
        created_at=row["created_at"],
        notifications=[
            AlertNotificationOut(
                channel=note["channel"],
                success=bool(note["success"]),
                error=note.get("error"),
                sent_at=note["sent_at"],
            )
            for note in row.get("notifications") or []
        ],
    )


@router.get(
    "/alerts",
    response_model=AlertListOut,
    summary="检索告警",
    responses={400: {"model": ErrorResponse}, 401: {"model": ErrorResponse}},
)
def list_alerts(
    request: Request,
    days: int = Query(7, ge=1, le=365),
    severity: str | None = None,
    product_id: str | None = None,
) -> AlertListOut:
    rows = get_alert_service(request).list(
        days=days, severity=severity, product_id=product_id
    )
    return AlertListOut(
        items=[_to_out(row) for row in rows], count=len(rows), days=days
    )
