"""运维探针：``/livez``、``/readyz``（api-spec 5.4）。

两个端点都刻意挂在 ``/v1`` 前缀之外：探针不该带 token，也不该随 API 版本
漂移。``/livez`` 恒 200 且不碰数据库；``/readyz`` 检查数据库可达与 schema
版本，未就绪返回 503。
"""

from __future__ import annotations

from fastapi import APIRouter

from api.errors import ApiError, ErrorCode
from api.schemas import DbStatus, ErrorResponse, LivezOut, ReadyzOut
from service.jobstore import readiness

router = APIRouter(tags=["ops"])


@router.get(
    "/livez",
    response_model=LivezOut,
    summary="进程存活探针",
    description="恒返回 200，不访问数据库。用于 liveness probe。",
)
def livez() -> LivezOut:
    return LivezOut(status="ok")


@router.get(
    "/readyz",
    response_model=ReadyzOut,
    summary="就绪探针",
    description="数据库可达且 schema_version 已应用到当前版本时返回 200。",
    responses={
        503: {
            "model": ErrorResponse,
            "description": "数据库不可达或 schema 版本落后",
        }
    },
)
def readyz() -> ReadyzOut:
    state = readiness()
    if not state.ready:
        raise ApiError(
            ErrorCode.INTERNAL,
            "服务未就绪",
            status=503,
            details={
                "reason": state.reason,
                "schema_version": state.schema_version,
                "expected_schema_version": state.expected_schema_version,
            },
        )
    return ReadyzOut(
        status="ok",
        db=DbStatus(
            reachable=True,
            schema_version=state.schema_version,
            expected_schema_version=state.expected_schema_version,
        ),
    )
