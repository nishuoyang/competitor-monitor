"""JSON API：全部数据操作复用 tools/ 与 storage/ 的确定性函数。

注意：含 product_id 的端点使用 query 参数而非路径参数——
uvicorn 会把 %2F 预解码为 /，github:facebook/react 这类含斜杠的 id
无法可靠走路径参数。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from appstore_live.service import AppStoreInputError
from service.alert_service import AlertService
from service.approval_service import ApprovalService
from service.product_service import (
    InvalidProductArgs,
    ProductNotFound,
    ProductService,
)
from service.run_service import RunService
from tools.helpers import get_db
from webapp.schedule_store import load_schedule_settings, save_schedule_settings
from webapp.scheduler_web import apply_web_schedule

router = APIRouter(prefix="/api")


def _products(request: Request) -> ProductService:
    return request.app.state.product_service


def _alerts(request: Request) -> AlertService:
    return request.app.state.alert_service


def _runs(request: Request) -> RunService:
    return request.app.state.run_service


def _approvals(request: Request) -> ApprovalService:
    return request.app.state.approval_service


def _runner(request: Request):
    """仅 Web 调度器重建触发器时还需要 runner 本身。"""
    return request.app.state.runner


def _appstore_service(request: Request):
    return request.app.state.appstore_service


def _appstore_scheduler(request: Request):
    return request.app.state.appstore_scheduler


# --- overview ---

@router.get("/overview")
def overview(request: Request):
    today = datetime.now().date().isoformat() + "T00:00:00"
    pending = _approvals(request).list_pending()
    notif = _alerts(request).notification_summary(7)
    return {
        "active_products": len(_products(request).list(active_only=True)),
        "today_alerts": _alerts(request).count_since(today),
        "pending_count": len(pending),
        "pending": [{"token": v.token, "alerts": v.alerts} for v in pending],
        "notification_7d": {
            "success_rate": notif.get("success_rate"),
            "total": notif.get("total_attempts"),
            "sent": notif.get("successful"),
        },
        "recent_alerts": _alerts(request).recent(days=7, limit=10),
        "recent_checks": _runs(request).recent_eval_runs(days=7, limit=10),
        "running": _runs(request).running,
    }


# --- scheduler settings ---

class ScheduleUpdate(BaseModel):
    interval_minutes: int = Field(0, ge=0)
    start_now: bool = False
    start_at: str | None = None


@router.get("/schedule")
def schedule_settings_get(request: Request):
    settings = load_schedule_settings()
    settings["scheduler_active"] = request.app.state.scheduler is not None
    return settings


@router.post("/schedule")
def schedule_settings_update(body: ScheduleUpdate, request: Request):
    try:
        settings = save_schedule_settings(
            body.interval_minutes,
            body.start_now,
            body.start_at,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))

    scheduler = request.app.state.scheduler
    rescheduled = False
    if scheduler is not None:
        apply_web_schedule(scheduler, _runner(request), settings)
        rescheduled = True
    settings["scheduler_active"] = rescheduled
    return settings


# --- products ---

class ProductCreate(BaseModel):
    product_id: str = Field(min_length=1)
    source: str = Field(min_length=1)
    metric: str = Field(min_length=1)
    args: dict[str, Any] | None = None


@router.get("/products")
def list_products_api(request: Request, active_only: bool = False):
    # 响应体保持不变：页面依赖 {"products", "count"} 而不是裸数组
    products = _products(request).list(active_only=active_only)
    return {"products": products, "count": len(products)}


@router.post("/products")
def create_product(body: ProductCreate, request: Request):
    try:
        return _products(request).register(
            body.product_id, body.source, body.metric, body.args
        )
    except InvalidProductArgs as exc:
        raise HTTPException(400, str(exc))


@router.post("/products/pause")
def pause_product(product_id: str, request: Request):
    try:
        return _products(request).deactivate(product_id)
    except ProductNotFound as exc:
        raise HTTPException(404, str(exc))


@router.post("/products/resume")
def resume_product(product_id: str, request: Request):
    try:
        return _products(request).reactivate(product_id)
    except ProductNotFound as exc:
        raise HTTPException(404, str(exc))


@router.post("/products/check")
def check_product(product_id: str, request: Request):
    try:
        product = _products(request).require(product_id)
    except ProductNotFound as exc:
        raise HTTPException(404, str(exc))
    _runs(request).submit_console_check(product)
    return {"submitted": True, "product_id": product_id}


@router.post("/check-all")
def check_all(request: Request):
    products = _products(request).list(active_only=True)
    for product in products:
        _runs(request).submit_console_check(product)
    return {"submitted": len(products)}


@router.get("/products/series")
def series_api(request: Request, product_id: str, days: int = 30):
    try:
        return _products(request).series(product_id, days)
    except ProductNotFound as exc:
        raise HTTPException(404, str(exc))


# --- App Store live ratings ---

class AppStoreAppCreate(BaseModel):
    input: str = Field(min_length=1)
    country: str = "cn"


@router.get("/appstore/apps")
def appstore_apps(request: Request):
    service = _appstore_service(request)
    registered = {
        row["product_id"]
        for row in get_db().list_products(active_only=False)
    }
    apps = [
        service.public_app(app)
        for app in service.db.list_appstore_apps(active_only=True)
    ]
    scheduler = _appstore_scheduler(request)
    for app in apps:
        app["registered"] = f"appstore:{app['app_id']}" in registered
        app["scheduler_running"] = bool(
            scheduler
            and scheduler.scheduler.running
            and scheduler.scheduler.get_job(f"appstore-live-{app['app_id']}")
        )
    return {"apps": apps, "count": len(apps)}


@router.post("/appstore/apps")
def appstore_add(body: AppStoreAppCreate, request: Request):
    try:
        app = _appstore_service(request).add_app(body.input, body.country)
    except AppStoreInputError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc
    scheduler = _appstore_scheduler(request)
    if scheduler is not None:
        scheduler.reload_jobs()
    return app


@router.post("/appstore/apps/remove")
def appstore_remove(app_id: str, request: Request):
    service = _appstore_service(request)
    if not service.get_app(app_id):
        raise HTTPException(404, f"App Store app not found: {app_id}")
    service.remove_app(app_id)
    scheduler = _appstore_scheduler(request)
    if scheduler is not None:
        scheduler.reload_jobs()
    return {"removed": True, "app_id": app_id}


@router.post("/appstore/apps/register")
def appstore_register(app_id: str, request: Request):
    try:
        return _appstore_service(request).sync_to_registry(app_id)
    except Exception as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/appstore/overview")
def appstore_overview(request: Request, window: str = "1h"):
    try:
        data = _appstore_service(request).build_overview(window)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    scheduler = _appstore_scheduler(request)
    data["refresh_seconds"] = 10
    data["collection_seconds"] = 30
    data["scheduler"] = {
        "running": bool(scheduler and scheduler.scheduler.running),
        "next_run_at": None,
    }
    return data


# --- HITL ---

class DecisionIn(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    # P1-2: per-alert verdicts, keyed by alert_id (as string).
    alert_decisions: dict[str, str] | None = None
    decided_by: str = Field("web", max_length=32)


@router.get("/hitl/pending")
def hitl_pending(request: Request):
    return {
        "pending": [
            {
                "token": v.token,
                "alerts": v.alerts,
                "created_at": v.created_at,
                "deadline": v.expires_at,
                "timeout_minutes": v.timeout_minutes,
                "timeout_consequence": v.timeout_consequence,
                "thread_id": v.thread_id,
                "restored": v.restored,
                "product_id": v.product_id,
                "impact": v.impact,
            }
            for v in _approvals(request).list_pending()
        ]
    }


@router.get("/hitl/decisions")
def hitl_decisions(request: Request, limit: int = 50):
    """审计视图：每条告警的决策、审批人、时间与原因。"""
    return {"decisions": _approvals(request).list_decisions(limit)}


@router.post("/hitl/{token}/decision")
def hitl_decision(token: str, body: DecisionIn, request: Request):
    try:
        result = _approvals(request).decide_console(
            token,
            body.decision,
            alert_decisions=body.alert_decisions,
            decided_by=body.decided_by,
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"恢复巡检失败: {e}")
    if result is None:
        raise HTTPException(404, "待确认告警不存在或已处理")
    return {"decision": body.decision, **result}


# --- observability (P2-1) --------------------------------------------------

@router.get("/runs")
def runs_api(request: Request, limit: int = 20):
    """Recent runs with real token/latency/tool-call usage metrics."""
    return {"runs": _runs(request).list_rows(limit)}


def healthz(request: Request):
    """Liveness + latest run usage metrics. Mounted at /healthz (no /api prefix)."""
    db = get_db()
    try:
        db.execute("SELECT 1")
        version_rows = db.execute("SELECT version FROM schema_version WHERE id = 1")
        db_ok = True
    except Exception:  # noqa: BLE001 — health check must never raise
        db_ok = False
        version_rows = []
    runs = _runs(request).list_rows(1) if db_ok else []
    return {
        "status": "ok" if db_ok else "degraded",
        "db": {
            "reachable": db_ok,
            "schema_version": version_rows[0]["version"] if version_rows else None,
        },
        "scheduler": {"active": request.app.state.scheduler is not None},
        "pending_hitl": len(_approvals(request).list_pending()),
        "latest_run": runs[0] if runs else None,
    }


# --- reports (P1-1) --------------------------------------------------------

def _alert_key(alert: dict[str, Any]) -> tuple:
    return (
        alert.get("product_id"),
        alert.get("alert_type"),
        alert.get("severity"),
        alert.get("detail"),
    )


def _report_diff(
    previous: dict[str, Any] | None, current: dict[str, Any]
) -> dict[str, Any]:
    prev_alerts = previous["alerts"] if previous else []
    cur_alerts = current["alerts"]
    prev_keys = {_alert_key(a) for a in prev_alerts}
    cur_keys = {_alert_key(a) for a in cur_alerts}
    return {
        "new_alerts": [a for a in cur_alerts if _alert_key(a) not in prev_keys],
        "resolved_alerts": [a for a in prev_alerts if _alert_key(a) not in cur_keys],
        "alert_count_delta": len(cur_alerts) - len(prev_alerts),
        "check_count_delta": current["check_count"]
        - (previous["check_count"] if previous else 0),
    }


@router.post("/reports/backfill")
def reports_backfill():
    """Index historical report files created before the reports table existed."""
    from tools.report import backfill_reports

    return backfill_reports()


@router.get("/reports")
def reports_list(limit: int = 50):
    from tools.report import backfill_reports

    db = get_db()
    if db.count_reports() == 0:
        backfill_reports()  # lazy, idempotent: first visit shows history
    return {"reports": db.list_reports(limit), "count": db.count_reports()}


@router.get("/reports/{report_id}/raw")
def report_raw(report_id: str):
    """Serve the on-disk report with a locked-down CSP for iframe preview."""
    from tools import report as report_tools

    row = get_db().get_report(report_id)
    if row is None:
        raise HTTPException(404, f"报告不存在: {report_id}")
    target = Path(row["path"]).resolve()
    root = Path(report_tools._REPORT_DIR).resolve()
    if target.parent != root:
        raise HTTPException(403, "报告路径不在允许目录内")
    if not target.is_file():
        raise HTTPException(404, "报告文件已丢失")
    media = "text/html" if row["format"] == "html" else "text/markdown"
    return Response(
        content=target.read_text(encoding="utf-8"),
        media_type=f"{media}; charset=utf-8",
        headers={
            "Content-Security-Policy": (
                "default-src 'none'; style-src 'unsafe-inline'; "
                "img-src data:; base-uri 'none'; form-action 'none'"
            ),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.get("/reports/{report_id}")
def report_detail(report_id: str):
    db = get_db()
    current = db.get_report(report_id)
    if current is None:
        raise HTTPException(404, f"报告不存在: {report_id}")
    previous = db.get_previous_report(report_id)
    return {
        "report": current,
        "previous": previous,
        "diff": _report_diff(previous, current),
    }


# --- alerts / notifications ---

@router.get("/alerts")
def alerts_api(
    request: Request,
    days: int = 7,
    severity: str | None = None,
    product_id: str | None = None,
):
    return {
        "alerts": _alerts(request).list(
            days=days, severity=severity, product_id=product_id
        )
    }


@router.get("/notifications")
def notifications_api(request: Request, days: int = 7):
    service = _alerts(request)
    return {
        "summary": service.notification_summary(days),
        "logs": service.notification_logs(days),
    }
