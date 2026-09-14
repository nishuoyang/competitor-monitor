"""独立 App Store 实时评分调度器。"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.schedulers.base import SchedulerNotRunningError
from apscheduler.triggers.interval import IntervalTrigger

logger = logging.getLogger(__name__)


class AppStoreLiveScheduler:
    def __init__(self, service, interval_seconds: int = 30) -> None:
        self.service = service
        self.interval_seconds = interval_seconds
        self.scheduler = BackgroundScheduler()

    def start(self) -> None:
        self.scheduler.start()
        self.reload_jobs()

    def reload_jobs(self) -> None:
        self.scheduler.remove_all_jobs()
        for app_id in self.service.list_active_app_ids():
            self._add_app_job(app_id)
        self._add_cleanup_job()

    def _add_app_job(self, app_id: str) -> None:
        self.scheduler.add_job(
            self._collect,
            trigger=IntervalTrigger(seconds=self.interval_seconds, jitter=2),
            args=[app_id],
            id=f"appstore-live-{app_id}",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=15,
        )

    def _add_cleanup_job(self) -> None:
        self.scheduler.add_job(
            self._cleanup,
            trigger=IntervalTrigger(minutes=5),
            id="appstore-cleanup",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )

    def _collect(self, app_id: str) -> None:
        try:
            self.service.collect_app(app_id)
        except Exception:
            logger.exception("App Store live collection failed: %s", app_id)

    def _cleanup(self) -> None:
        now = datetime.now()
        self.service.db.cleanup_appstore_history(
            (now - timedelta(hours=24)).isoformat(timespec="seconds"),
            (now - timedelta(days=30)).isoformat(timespec="seconds"),
        )

    def shutdown(self) -> None:
        try:
            self.scheduler.shutdown(wait=False)
        except SchedulerNotRunningError:
            self.scheduler.remove_all_jobs()
