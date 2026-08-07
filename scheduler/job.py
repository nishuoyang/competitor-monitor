"""APScheduler integration — periodic automatic checks.

Each monitored repo runs one agent check on a daily cron trigger. The
scheduler owns the loop: a single repo is enough for now, extend with a
per-product registry when multiple products are tracked.
"""

from __future__ import annotations

import logging
from typing import Any

import config
from agent.core import Agent, AgentError

logger = logging.getLogger(__name__)


def run_daily_check(repo: str) -> None:
    """Run one agent check on a repo.

    Never raises: a failing check must not kill the scheduler loop. The
    result is logged and returned for tests.
    """
    logger.info("Scheduled check starting: %s", repo)
    try:
        # Scheduler runs are non-interactive: use the default auto-approve
        # provider so a critical alert never blocks the loop waiting on a
        # human (the alert is still created and notified).
        agent = Agent()
        answer, _pending = agent.run(
            f"请对 GitHub 仓库 {repo} 执行一次竞品巡检。"
        )
        logger.info("Scheduled check done: %s\n%s", repo, answer)
        return answer
    except AgentError as e:
        logger.error("Scheduled check failed for %s: %s", repo, e)
        return None


def register_jobs(scheduler: Any, repos: list[str]) -> None:
    """Register a daily cron job per repo.

    Args:
        scheduler: an APScheduler BlockingScheduler (or AsyncIOScheduler).
        repos: list of "owner/repo" strings to monitor.

    Raises:
        ValueError: if `repos` is empty.
    """
    if not repos:
        raise ValueError("No repos to monitor; pass at least one --repo entry")

    from apscheduler.triggers.cron import CronTrigger

    trigger = CronTrigger(hour=config.SCHEDULE_HOUR, minute=config.SCHEDULE_MINUTE)
    for repo in repos:
        scheduler.add_job(
            run_daily_check,
            trigger=trigger,
            args=[repo],
            id=f"daily-check-{repo.replace('/', '-')}",
            replace_existing=True,
        )
    logger.info(
        "Registered %d daily job(s) at %02d:%02d: %s",
        len(repos),
        config.SCHEDULE_HOUR,
        config.SCHEDULE_MINUTE,
        ", ".join(repos),
    )
