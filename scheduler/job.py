"""APScheduler integration — reserved for phase 2.

The runner function is already wired so phase 2 only needs to add a
scheduler instance. Currently a single daily job per repo; extend with a
per-product registry when multiple products are tracked.
"""

from __future__ import annotations

import config
from agent.core import Agent


def run_daily_check(repo: str) -> None:
    """Run one agent check on a repo. Called by the scheduler."""
    agent = Agent()
    agent.run(f"请对 GitHub 仓库 {repo} 执行一次竞品巡检。")


def register_jobs(scheduler: "BlockingScheduler", repos: list[str]) -> None:
    """Register a daily cron job per repo (phase-2 entry point).

    Args:
        scheduler: a configured APScheduler BlockingScheduler.
        repos: list of "owner/repo" strings to monitor.
    """
    # Imported lazily so phase 1 runs without APScheduler installed.
    from apscheduler.triggers.cron import CronTrigger

    trigger = CronTrigger(hour=config.SCHEDULE_HOUR, minute=0)
    for repo in repos:
        scheduler.add_job(
            run_daily_check,
            trigger=trigger,
            args=[repo],
            id=f"daily-check-{repo.replace('/', '-')}",
            replace_existing=True,
        )
