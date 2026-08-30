"""APScheduler 集成 —— 周期性自动巡检。

每个被监控的产品在每日 cron 触发时运行一次 agent 巡检。
调度器持有主循环：通过产品注册表遍历所有 active 产品，
逐个注册每日定时任务。
"""

from __future__ import annotations

import logging
from typing import Any

import config
from agent.core import Agent, AgentError

logger = logging.getLogger(__name__)


def build_check_task(product: dict) -> str:
    """从注册表行构造巡检任务消息（CLI 与 Web 共用）。"""
    pid = product["product_id"]
    return (
        f"对注册产品 {pid} 执行例行巡检：用 {product['source']} 源采集 "
        f"{product['metric']} 指标，与 30 天基线对比，异常则告警。"
        f"采集参数: {product.get('args') or {}}"
    )


def run_daily_check(product: dict) -> None:
    """Run one agent check for a registered product.

    Never raises: a failing check must not kill the scheduler loop. The
    result is logged and returned for tests.

    Args:
        product: registry row with product_id / source / args / metric.
    """
    pid = product["product_id"]
    logger.info("Scheduled check starting: %s", pid)
    try:
        # Scheduler runs are non-interactive: use the default auto-approve
        # provider so a critical alert never blocks the loop waiting on a
        # human (the alert is still created and notified).
        agent = Agent()
        task = build_check_task(product)
        answer, _pending = agent.run(task)
        logger.info("Scheduled check done: %s\n%s", pid, answer)
        return answer
    except AgentError as e:
        logger.error("Scheduled check failed for %s: %s", pid, e)
        return None


def register_jobs(scheduler: Any) -> None:
    """Register a daily cron job per active registered product.

    Args:
        scheduler: an APScheduler BlockingScheduler (or AsyncIOScheduler).

    Raises:
        ValueError: if no active products are registered.
    """
    from apscheduler.triggers.cron import CronTrigger
    from tools.helpers import get_db

    products = get_db().list_products(active_only=True)
    if not products:
        raise ValueError(
            "No active products in the registry. Register one first, e.g. "
            "python main.py --register 'github:facebook/react' github latest_version "
            "'{\"owner\": \"facebook\", \"repo\": \"react\"}'"
        )

    trigger = CronTrigger(hour=config.SCHEDULE_HOUR, minute=config.SCHEDULE_MINUTE)
    for p in products:
        scheduler.add_job(
            run_daily_check,
            trigger=trigger,
            args=[p],
            id=f"daily-check-{p['product_id'].replace('/', '-').replace(':', '-')}",
            replace_existing=True,
        )
    logger.info(
        "Registered %d daily job(s) at %02d:%02d: %s",
        len(products),
        config.SCHEDULE_HOUR,
        config.SCHEDULE_MINUTE,
        ", ".join(p["product_id"] for p in products),
    )
