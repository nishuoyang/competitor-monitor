"""对外 REST 服务的应用工厂。

与 ``webapp.app.create_app`` 是两个独立应用：那边服务 Jinja2 页面与
``/api/*`` 内部接口，这边只服务 ``/v1/*`` 与运维探针。

启动方式（阶段 4 会包进容器）::

    uvicorn api.app:create_app --factory --port 8080

启动时做两件事，且都**不允许**拖垮进程：

1. 从 ``hitl_pending`` 恢复待审批项，并启动超时循环；
2. 把重启前仍排在队列里的 run 重新入队（``created`` 表示 agent 从未启动，
   没有任何副作用，重排是安全的）。

数据库不可达时照样启动，由 ``/readyz`` 如实报 503——探针的职责是报告状态，
不是阻止进程起来。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI

import config
from api.deps import (
    RequestIdMiddleware,
    enforce_rate_limit,
    require_api_key,
)
from api.errors import register_exception_handlers
from api.routers import alerts, approvals, ops, products, runs
from service.alert_service import AlertService
from service.approval_service import ApprovalService, PendingRegistry
from service.product_service import ProductService
from service.rate_limit import RateLimiter
from service.run_service import RunService, TaskRunner

logger = logging.getLogger(__name__)

API_VERSION = "1.0.0"

#: ``/v1`` 的守卫：先限流（保护 CPU），再验 key。探针与文档不挂这两个依赖。
_V1_GUARDS = [Depends(enforce_rate_limit), Depends(require_api_key)]


def create_app() -> FastAPI:
    """构造对外 API 应用；不依赖数据库在构造期可达。"""
    registry = PendingRegistry()
    runner = TaskRunner(registry, source="api")
    run_service = RunService(runner, registry)
    approval_service = ApprovalService(registry)
    product_service = ProductService()
    alert_service = AlertService()
    limiter = RateLimiter(config.API_RATE_LIMIT_PER_MINUTE)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            registry.restore_from_db()
        except Exception as exc:  # noqa: BLE001 — 启动不能被陈旧数据拖垮
            logger.warning("HITL restore skipped: %s", exc)
        registry.start_timeout_loop()
        try:
            try:
                run_service.recover_orphans()
            except Exception as exc:  # noqa: BLE001 — DB 不可达时仍要能起来
                logger.warning("orphan recovery skipped: %s", exc)
            yield
        finally:
            registry.stop_timeout_loop()
            runner.shutdown()

    app = FastAPI(
        title="competitor-monitor API",
        version=API_VERSION,
        description="竞品巡检的作业式 REST 接口，规格见 docs/api-spec.md。",
        lifespan=lifespan,
    )
    app.state.registry = registry
    app.state.runner = runner
    app.state.run_service = run_service
    app.state.approval_service = approval_service
    app.state.product_service = product_service
    app.state.alert_service = alert_service
    app.state.api_rate_limiter = limiter

    app.add_middleware(RequestIdMiddleware)
    register_exception_handlers(app)
    # 探针在 /v1 之外，不挂守卫（探针不该带 token）。
    app.include_router(ops.router)
    for router in (runs.router, approvals.router, products.router, alerts.router):
        app.include_router(router, dependencies=_V1_GUARDS)
    return app
