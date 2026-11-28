"""对外 REST 服务的应用工厂。

与 ``webapp.app.create_app`` 是两个独立应用：那边服务 Jinja2 页面与
``/api/*`` 内部接口，这边只服务 ``/v1/*`` 与运维探针。

启动方式（阶段 4 会包进容器）::

    uvicorn api.app:create_app --factory --port 8080
"""

from __future__ import annotations

from fastapi import FastAPI

from api.deps import RequestIdMiddleware
from api.errors import register_exception_handlers
from api.routers import ops

API_VERSION = "1.0.0"


def create_app() -> FastAPI:
    """构造对外 API 应用。

    阶段 1 只挂运维探针；``/v1`` 各资源路由随阶段 2–4 接入。这里不做任何
    数据库或调度器初始化——工厂必须能在没有 DB 的环境里被 import 与启动，
    否则容器健康检查会先于数据库失败。
    """
    app = FastAPI(
        title="competitor-monitor API",
        version=API_VERSION,
        description="竞品巡检的作业式 REST 接口，规格见 docs/api-spec.md。",
    )
    app.add_middleware(RequestIdMiddleware)
    register_exception_handlers(app)
    app.include_router(ops.router)
    return app
