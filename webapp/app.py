"""FastAPI 应用工厂：Web 管理台（页面 + JSON API + HITL 队列 + 调度器）。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from webapp import api, pages
from webapp.hitl import PendingRegistry, TaskRunner

BASE_DIR = Path(__file__).parent


def create_app(scheduler_enabled: bool = True, timeout_minutes: int | None = None) -> FastAPI:
    registry = PendingRegistry(timeout_minutes=timeout_minutes)
    runner = TaskRunner(registry)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        registry.start_timeout_loop()
        scheduler = None
        if scheduler_enabled:
            from webapp.scheduler_web import start_scheduler

            scheduler = start_scheduler(app.state.runner)
            app.state.scheduler = scheduler
        yield
        if scheduler is not None:
            scheduler.shutdown(wait=False)
            app.state.scheduler = None
        registry.stop_timeout_loop()

    app = FastAPI(title="competitor-monitor web console", lifespan=lifespan)
    app.state.registry = registry
    app.state.runner = runner
    app.state.scheduler = None
    app.state.templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
    app.include_router(pages.router)
    app.include_router(api.router)
    return app
