"""APScheduler 集成 —— 周期性自动巡检。

通过产品注册表遍历所有 active 产品，为每个产品注册定时任务。
默认使用每日 cron；配置分钟间隔后改用 IntervalTrigger。
"""

from __future__ import annotations

import logging
from typing import Any

from agent.core import Agent, AgentError
from scheduler.schedule import build_schedule_trigger, schedule_description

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
        answer, pending = agent.run(task)
        if pending:
            decision = agent.approval_provider.confirm(pending)
            logger.info(
                "Scheduled check paused for HITL: %s (%d critical alert(s), %s)",
                pid,
                len(pending),
                decision,
            )
            answer = agent.resume(decision == "approved")
        logger.info("Scheduled check done: %s\n%s", pid, answer)
        return answer
    except AgentError as e:
        logger.error("Scheduled check failed for %s: %s", pid, e)
        return None


def register_jobs(
    scheduler: Any,
    interval_minutes: int | None = None,
    start_now: bool | None = None,
    start_at: str | None = None,
) -> str:
    """Register one scheduled job per active registered product.

    Args:
        scheduler: an APScheduler BlockingScheduler (or AsyncIOScheduler).
        interval_minutes: positive value enables interval mode; 0 keeps the
            daily cron; None reads ``config.SCHEDULE_INTERVAL_MINUTES``.
        start_now: anchor an interval schedule at the scheduler start minute.
        start_at: override the fixed HH:MM clock time.

    Raises:
        ValueError: if no active products are registered.

    Returns:
        Human-readable schedule description.
    """
    from tools.helpers import get_db

    products = get_db().list_products(active_only=True)
    if not products:
        raise ValueError(
            "No active products in the registry. Register one first, e.g. "
            "python main.py --register 'github:facebook/react' github latest_version "
            "'{\"owner\": \"facebook\", \"repo\": \"react\"}'"
        )

    trigger = build_schedule_trigger(interval_minutes, start_now, start_at)
    for p in products:
        scheduler.add_job(
            run_daily_check,
            trigger=trigger,
            args=[p],
            id=f"daily-check-{p['product_id'].replace('/', '-').replace(':', '-')}",
            replace_existing=True,
        )
    description = schedule_description(interval_minutes, start_now, start_at)
    logger.info(
        "Registered %d scheduled job(s); %s: %s",
        len(products),
        description,
        ", ".join(p["product_id"] for p in products),
    )
    return description
