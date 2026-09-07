"""Web 模式调度器：定时巡检经 TaskRunner 异步提交，
critical 告警统一进入 Web HITL 队列（与手动触发行为一致）。"""

from __future__ import annotations

import logging

from apscheduler.schedulers.background import BackgroundScheduler

from scheduler.job import build_check_task
from scheduler.schedule import build_schedule_trigger, schedule_description
from tools.helpers import get_db
from webapp.schedule_store import load_schedule_settings

logger = logging.getLogger(__name__)


def apply_web_schedule(
    scheduler: BackgroundScheduler,
    runner,
    settings: dict,
) -> str:
    """Replace all Web scheduled jobs with the given settings."""
    start_at = None if settings["start_now"] else settings.get("start_at")
    trigger = build_schedule_trigger(
        settings["interval_minutes"],
        settings["start_now"],
        start_at,
    )
    scheduler.remove_all_jobs()
    products = get_db().list_products(active_only=True)
    for p in products:
        task = build_check_task(p)
        scheduler.add_job(
            runner.submit_check,
            trigger=trigger,
            args=[task],
            id=f"web-check-{p['product_id'].replace('/', '-').replace(':', '-')}",
            replace_existing=True,
        )
    description = schedule_description(
        settings["interval_minutes"],
        settings["start_now"],
        start_at,
    )
    logger.info(
        "Web scheduler jobs refreshed; %s (%d product(s))",
        description,
        len(products),
    )
    return description


def build_web_scheduler(
    runner,
    interval_minutes: int | None = None,
    start_now: bool | None = None,
    start_at: str | None = None,
) -> BackgroundScheduler:
    """构建并 start 后台调度器；无 active 产品也启动（空任务）。

    显式参数供测试/旧调用注入；未传时从 SQLite/环境读取调度设置。
    """
    settings = load_schedule_settings()
    if interval_minutes is not None:
        settings["interval_minutes"] = interval_minutes
    if start_now is not None:
        settings["start_now"] = start_now
    if start_at is not None:
        settings["start_at"] = start_at

    scheduler = BackgroundScheduler()
    description = apply_web_schedule(scheduler, runner, settings)
    scheduler.start()
    logger.info("Web scheduler started; %s", description)
    return scheduler


def start_scheduler(runner) -> BackgroundScheduler:
    """webapp.app lifespan 的接入点（任务 2 已按此名接线）。"""
    return build_web_scheduler(runner)
