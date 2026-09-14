"""JSON API：全部数据操作复用 tools/ 与 storage/ 的确定性函数。

注意：含 product_id 的端点使用 query 参数而非路径参数——
uvicorn 会把 %2F 预解码为 /，github:facebook/react 这类含斜杠的 id
无法可靠走路径参数。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from appstore_live.service import AppStoreInputError
from scheduler.job import build_check_task
from tools import registry as registry_tools
from tools.helpers import get_db
from webapp.schedule_store import load_schedule_settings, save_schedule_settings
from webapp.scheduler_web import apply_web_schedule

router = APIRouter(prefix="/api")


def _registry(request: Request):
    return request.app.state.registry


def _runner(request: Request):
    return request.app.state.runner


def _appstore_service(request: Request):
    return request.app.state.appstore_service


def _appstore_scheduler(request: Request):
    return request.app.state.appstore_scheduler


def _find_product(db, product_id: str) -> dict | None:
    for r in db.list_products(active_only=False):
        if r["product_id"] == product_id:
            return r
    return None


# --- overview ---

@router.get("/overview")
def overview(request: Request):
    db = get_db()
    today = datetime.now().date().isoformat() + "T00:00:00"
    n_today = db.execute(
        "SELECT COUNT(*) AS n FROM alerts WHERE created_at >= ?", (today,)
    )[0]["n"]
    pending = _registry(request).list_pending()
    notif = db.notification_summary(7)
    recent = db.query_alerts(days=7)[:10]
    return {
        "active_products": len(db.list_products(active_only=True)),
        "today_alerts": n_today,
        "pending_count": len(pending),
        "pending": [{"token": r.token, "alerts": r.alerts} for r in pending],
        "notification_7d": {
            "success_rate": notif.get("success_rate"),
            "total": notif.get("total_attempts"),
            "sent": notif.get("successful"),
        },
        "recent_alerts": recent,
        "recent_checks": db.recent_eval_runs(days=7, limit=10),
        "running": _runner(request).running,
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
def list_products_api(active_only: bool = False):
    return registry_tools.list_products(active_only=active_only)


@router.post("/products")
def create_product(body: ProductCreate):
    if ":" not in body.product_id:
        raise HTTPException(
            400, "product_id 应形如 source:xxx（如 github:facebook/react）"
        )
    try:
        return registry_tools.register_product(
            body.product_id, body.source, body.metric, body.args
        )
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/products/pause")
def pause_product(product_id: str):
    if not _find_product(get_db(), product_id):
        raise HTTPException(404, f"产品不存在: {product_id}")
    return registry_tools.unregister_product(product_id)


@router.post("/products/resume")
def resume_product(product_id: str):
    db = get_db()
    row = _find_product(db, product_id)
    if not row:
        raise HTTPException(404, f"产品不存在: {product_id}")
    db.upsert_product(product_id, row["source"], row["args"], row["metric"])
    return {"active": True, "product_id": product_id}


@router.post("/products/check")
def check_product(product_id: str, request: Request):
    db = get_db()
    row = _find_product(db, product_id)
    if not row:
        raise HTTPException(404, f"产品不存在: {product_id}")
    _runner(request).submit_check(
        build_check_task(row), product_id=row["product_id"]
    )
    return {"submitted": True, "product_id": product_id}


@router.post("/check-all")
def check_all(request: Request):
    products = get_db().list_products(active_only=True)
    for p in products:
        _runner(request).submit_check(
            build_check_task(p), product_id=p["product_id"]
        )
    return {"submitted": len(products)}


@router.get("/products/series")
def series_api(request: Request, product_id: str, days: int = 30):
    db = get_db()
    row = _find_product(db, product_id)
    if not row:
        raise HTTPException(404, f"产品不存在: {product_id}")
    metric = row["metric"]
    points = db.query_raw(product_id, metric, days)
    baseline = db.get_baseline(product_id, metric, days)
    return {
        "product_id": product_id,
        "metric": metric,
        "points": [
            {"collected_at": p["collected_at"], "value": p["value"]}
            for p in points
        ],
        "baseline": baseline["value"] if baseline else None,
    }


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


@router.get("/hitl/pending")
def hitl_pending(request: Request):
    runs = _registry(request).list_pending()
    return {
        "pending": [
            {
                "token": r.token,
                "alerts": r.alerts,
                "created_at": r.created_at.isoformat(),
                "deadline": r.deadline.isoformat(),
            }
            for r in runs
        ]
    }


@router.post("/hitl/{token}/decision")
def hitl_decision(token: str, body: DecisionIn, request: Request):
    run = _registry(request).pop(token)
    if run is None:
        raise HTTPException(404, "待确认告警不存在或已处理")
    try:
        final_answer = run.agent.resume(body.decision == "approve")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"恢复巡检失败: {e}")
    return {"decision": body.decision, "final_answer": final_answer}


# --- alerts / notifications ---

@router.get("/alerts")
def alerts_api(days: int = 7, severity: str | None = None, product_id: str | None = None):
    return {"alerts": get_db().query_alerts(days, severity, product_id)}


@router.get("/notifications")
def notifications_api(days: int = 7):
    db = get_db()
    return {"summary": db.notification_summary(days), "logs": db.query_notifications(days)}
