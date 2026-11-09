"""页面路由：Jinja2 渲染 HTML 骨架，数据由前端 fetch /api/* 填充。"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

router = APIRouter()


def _render(request: Request, name: str, active: str) -> HTMLResponse:
    templates = request.app.state.templates
    # starlette >=1.0 签名：TemplateResponse(request, name, context)，request 自动进上下文。
    return templates.TemplateResponse(request, name, {"active": active})


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    return _render(request, "dashboard.html", "dashboard")


@router.get("/products", response_class=HTMLResponse)
def products(request: Request):
    return _render(request, "products.html", "products")


@router.get("/alerts", response_class=HTMLResponse)
def alerts(request: Request):
    return _render(request, "alerts.html", "alerts")


@router.get("/notifications", response_class=HTMLResponse)
def notifications(request: Request):
    return _render(request, "notifications.html", "notifications")


@router.get("/appstore", response_class=HTMLResponse)
def appstore(request: Request):
    return _render(request, "appstore.html", "appstore")


@router.get("/reports", response_class=HTMLResponse)
def reports(request: Request):
    return _render(request, "reports.html", "reports")
