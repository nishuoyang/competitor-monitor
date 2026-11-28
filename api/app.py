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

from fastapi import FastAPI

from api.deps import RequestIdMiddleware
from api.errors import register_exception_handlers
from api.routers import approvals, ops, runs
from service.approval_service import ApprovalService, PendingRegistry
from service.run_service import RunService, TaskRunner

logger = logging.getLogger(__name__)

API_VERSION = "1.0.0"


def create_app() -> FastAPI:
    """构造对外 API 应用；不依赖数据库在构造期可达。"""
    registry = PendingRegistry()
    runner = TaskRunner(registry, source="api")
    run_service = RunService(runner, registry)
    approval_service = ApprovalService(registry)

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

    app.add_middleware(RequestIdMiddleware)
    register_exception_handlers(app)
    app.include_router(ops.router)
    app.include_router(runs.router)
    app.include_router(approvals.router)
    return app
