"""``/v1/products``：产品注册表（api-spec 5.3）。

**路径参数偏离说明**：规格表里写的是 ``DELETE /v1/products/{product_id}``，
但同节末尾的硬约束是「含 product_id 的端点用 query 参数」——
``github:facebook/react`` 里的 ``/`` 会被 uvicorn 预解码，路径参数不可靠。
两条要求冲突时以硬约束为准，所以停用走
``DELETE /v1/products?product_id=github:facebook/react``。
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request, Response

from api.deps import get_product_service
from api.errors import ApiError, ErrorCode
from api.schemas import (
    ErrorResponse,
    ProductCreateIn,
    ProductListOut,
    ProductOut,
    ProductStateOut,
)
from service.product_service import InvalidProductArgs, ProductNotFound

router = APIRouter(prefix="/v1", tags=["products"])


def _to_out(row: dict) -> ProductOut:
    return ProductOut(
        product_id=row["product_id"],
        source=row["source"],
        args=row.get("args") or {},
        metric=row["metric"],
        active=bool(row.get("active")),
        created_at=row["created_at"],
    )


@router.get(
    "/products",
    response_model=ProductListOut,
    summary="产品注册表",
    responses={401: {"model": ErrorResponse}},
)
def list_products(
    request: Request,
    active_only: bool = Query(True, description="只列启用中的产品"),
) -> ProductListOut:
    rows = get_product_service(request).list(active_only=active_only)
    return ProductListOut(items=[_to_out(row) for row in rows], count=len(rows))


@router.post(
    "/products",
    status_code=201,
    response_model=ProductOut,
    summary="注册产品（已存在则更新）",
    description="新建返回 201；同 product_id 再次提交视为更新，返回 200。",
    responses={
        400: {"model": ErrorResponse, "description": "参数不合法"},
        401: {"model": ErrorResponse},
    },
)
def create_product(
    payload: ProductCreateIn, request: Request, response: Response
) -> ProductOut:
    service = get_product_service(request)
    existed = service.find(payload.product_id) is not None
    try:
        service.register(
            payload.product_id, payload.source, payload.metric, payload.args
        )
    except InvalidProductArgs as exc:
        raise ApiError(ErrorCode.INVALID_ARGUMENT, str(exc)) from exc
    response.status_code = 200 if existed else 201
    return _to_out(service.require(payload.product_id))


@router.delete(
    "/products",
    response_model=ProductStateOut,
    summary="停用产品（保留历史）",
    responses={
        404: {"model": ErrorResponse},
        401: {"model": ErrorResponse},
    },
)
def deactivate_product(
    request: Request,
    product_id: str = Query(..., min_length=1, description="query 参数，不是路径参数"),
) -> ProductStateOut:
    service = get_product_service(request)
    try:
        service.deactivate(product_id)
    except ProductNotFound as exc:
        raise ApiError(
            ErrorCode.PRODUCT_NOT_FOUND,
            str(exc),
            details={"product_id": product_id},
        ) from exc
    return ProductStateOut(product_id=product_id, active=False)
