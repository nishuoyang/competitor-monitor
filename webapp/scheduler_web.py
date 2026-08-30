"""Web 模式调度器：每日 cron 产生的巡检经 TaskRunner 异步提交，
critical 告警统一进入 Web HITL 队列（与手动触发行为一致）。"""

from __future__ import annotations

import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

import config
from scheduler.job import build_check_task
from tools.helpers import get_db

logger = logging.getLogger(__name__)


def build_web_scheduler(runner) -> BackgroundScheduler:
    """构建并 start 一个后台调度器；无 active 产品时也启动（空任务）。"""
    scheduler = BackgroundScheduler()
    trigger = CronTrigger(hour=config.SCHEDULE_HOUR, minute=config.SCHEDULE_MINUTE)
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
    scheduler.start()
    logger.info(
        "Web scheduler started with %d job(s) at %02d:%02d",
        len(products), config.SCHEDULE_HOUR, config.SCHEDULE_MINUTE,
    )
    return scheduler


def start_scheduler(runner) -> BackgroundScheduler:
    """webapp.app lifespan 的接入点（任务 2 已按此名接线）。"""
    return build_web_scheduler(runner)
