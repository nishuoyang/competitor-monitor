"""Web 模式调度器：定时巡检经 TaskRunner 异步提交。

P2-3：
- job_defaults 显式声明（misfire_grace_time / coalesce / max_instances），
  不再依赖 APScheduler 的隐式默认值。
- 每个 job 拥有独立 trigger 实例。
- 错过触发写 scheduler_runs 留痕并登记补跑。
- CLI --schedule 与 Web 共用 config.SCHEDULE_HITL_POLICY，HITL 语义一致。
"""

from __future__ import annotations

import logging

from apscheduler.events import EVENT_JOB_MISSED
from apscheduler.schedulers.background import BackgroundScheduler

import config
from scheduler.execution_log import record_catch_up, record_missed
from scheduler.job import build_check_task
from scheduler.schedule import build_schedule_trigger, schedule_description
from tools.helpers import get_db
from webapp.schedule_store import load_schedule_settings

logger = logging.getLogger(__name__)

JOB_DEFAULTS = {
    "coalesce": True,
    "max_instances": 1,
    "misfire_grace_time": config.SCHEDULE_MISFIRE_GRACE_SECONDS,
}


def _on_job_missed(event) -> None:
    """A missed trigger is auditable, not silently skipped."""
    record_missed(event.job_id, detail=f"scheduled_run_time={event.scheduled_run_time}")
    record_catch_up(event.job_id, detail="coalesced into next eligible run")


def apply_web_schedule(
    scheduler: BackgroundScheduler,
    runner,
    settings: dict,
) -> str:
    """Replace all Web scheduled jobs with the given settings."""
    start_at = None if settings["start_now"] else settings.get("start_at")
    hitl_policy = config.SCHEDULE_HITL_POLICY
    scheduler.remove_all_jobs()
    products = get_db().list_products(active_only=True)
    for p in products:
        # 每次循环新建 trigger：复用同一个可变 trigger 实例给 N 个 job
        # 会让「修改一个 job 的时间」意外影响其它 job。
        trigger = build_schedule_trigger(
            settings["interval_minutes"],
            settings["start_now"],
            start_at,
        )
        task = build_check_task(p)
        scheduler.add_job(
            runner.submit_check,
            trigger=trigger,
            args=[task, p["product_id"], hitl_policy],
            id=f"web-check-{p['product_id'].replace('/', '-').replace(':', '-')}",
            replace_existing=True,
            **JOB_DEFAULTS,
        )
    description = schedule_description(
        settings["interval_minutes"],
        settings["start_now"],
        start_at,
    )
    logger.info(
        "Web scheduler jobs refreshed; %s (%d product(s), hitl_policy=%s)",
        description,
        len(products),
        hitl_policy,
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

    scheduler = BackgroundScheduler(job_defaults=JOB_DEFAULTS)
    scheduler.add_listener(_on_job_missed, EVENT_JOB_MISSED)
    description = apply_web_schedule(scheduler, runner, settings)
    scheduler.start()
    logger.info("Web scheduler started; %s", description)
    return scheduler


def start_scheduler(runner) -> BackgroundScheduler:
    """webapp.app lifespan 的接入点（任务 2 已按此名接线）。"""
    return build_web_scheduler(runner)
