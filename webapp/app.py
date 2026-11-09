"""FastAPI 应用工厂：Web 管理台（页面 + JSON API + HITL 队列 + 调度器）。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from appstore_live.service import AppStoreLiveService
from webapp import api, pages
from webapp.appstore_scheduler import AppStoreLiveScheduler
from webapp.hitl import PendingRegistry, TaskRunner
from webapp.security import install_security

BASE_DIR = Path(__file__).parent


def _asset_version(static_dir: Path) -> str:
    """Cache-busting token derived from the newest static asset mtime.

    Static files are served without Cache-Control, so a browser that already
    loaded the page can keep running stale JS after a deploy. Appending this
    token to asset URLs makes every change a new URL.
    """
    newest = 0.0
    for path in static_dir.rglob("*"):
        if path.is_file():
            newest = max(newest, path.stat().st_mtime)
    return str(int(newest)) if newest else "0"


def create_app(scheduler_enabled: bool = True, timeout_minutes: int | None = None) -> FastAPI:
    registry = PendingRegistry(timeout_minutes=timeout_minutes)
    runner = TaskRunner(registry)
    appstore_service = AppStoreLiveService()
    appstore_scheduler = AppStoreLiveScheduler(appstore_service)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # P1-2: rebuild the pending HITL queue from SQLite after a restart.
        try:
            registry.restore_from_db()
        except Exception as exc:  # noqa: BLE001 — startup must not fail on a stale row
            import logging

            logging.getLogger(__name__).warning("HITL restore skipped: %s", exc)
        registry.start_timeout_loop()
        scheduler = None
        try:
            if scheduler_enabled:
                from webapp.scheduler_web import start_scheduler

                scheduler = start_scheduler(app.state.runner)
                app.state.scheduler = scheduler
                app.state.appstore_scheduler = appstore_scheduler
                appstore_scheduler.start()
            yield
        finally:
            appstore_to_stop = app.state.appstore_scheduler
            app.state.appstore_scheduler = None
            try:
                if appstore_to_stop is not None:
                    appstore_to_stop.shutdown()
            finally:
                try:
                    if scheduler is not None:
                        scheduler.shutdown(wait=False)
                finally:
                    app.state.scheduler = None
                    registry.stop_timeout_loop()

    app = FastAPI(title="competitor-monitor web console", lifespan=lifespan)
    app.state.registry = registry
    app.state.runner = runner
    app.state.scheduler = None
    app.state.appstore_service = appstore_service
    app.state.appstore_scheduler = None
    templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
    templates.env.globals["asset_version"] = _asset_version(BASE_DIR / "static")
    app.state.templates = templates
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
    app.include_router(pages.router)
    app.include_router(api.router)
    # P2-1: /healthz 挂在根路径（/api 前缀之外），便于探活与成本查询。
    app.add_api_route("/healthz", api.healthz, methods=["GET"], tags=["ops"])
    # P2-4: 可选 token 鉴权 / CSRF / 限流（默认关闭，本地演示无感）。
    install_security(app)
    return app
