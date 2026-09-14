from __future__ import annotations

from datetime import datetime, timedelta

import pytest


class FakeCollector:
    def collect(self, app_id, country="cn"):
        return {
            "product_id": f"appstore:{app_id}",
            "metric": "rating",
            "value": 4.25,
            "collected_at": "2026-09-14T10:00:00",
            "extras": {
                "rating_count": 123,
                "app_name": "Demo App",
                "icon_url": "https://example.com/icon.jpg",
            },
        }


class FailingCollector:
    def collect(self, app_id, country="cn"):
        from collectors.base import CollectorError

        raise CollectorError("temporary upstream failure")


def test_appstore_schema_and_app_crud(tmp_db):
    tmp_db.upsert_appstore_app(
        app_id="414478124",
        country="cn",
        name="微信",
        icon_url="https://example.com/icon.jpg",
    )
    rows = tmp_db.list_appstore_apps(active_only=True)

    assert len(rows) == 1
    assert rows[0]["app_id"] == "414478124"
    assert rows[0]["name"] == "微信"

    tmp_db.deactivate_appstore_app("414478124")
    assert tmp_db.list_appstore_apps(active_only=True) == []


def test_appstore_samples_and_rollups(tmp_db):
    tmp_db.upsert_appstore_app("1", "cn", "Demo", None)
    tmp_db.insert_appstore_sample("1", 4.0, 100, "2026-09-14T10:00:00")
    tmp_db.insert_appstore_sample("1", 5.0, 102, "2026-09-14T10:00:30")
    tmp_db.upsert_appstore_rollup("1", "2026-09-14T10:00:00", 4.0, 100)
    tmp_db.upsert_appstore_rollup("1", "2026-09-14T10:00:00", 5.0, 102)

    samples = tmp_db.query_appstore_samples("1", "2026-09-14T09:59:00")
    rollups = tmp_db.query_appstore_rollups("1", "2026-09-14T09:59:00")

    assert [r["rating"] for r in samples] == [4.0, 5.0]
    assert rollups[0]["avg_rating"] == 4.5
    assert rollups[0]["min_rating"] == 4.0
    assert rollups[0]["max_rating"] == 5.0
    assert rollups[0]["sample_count"] == 2


def test_appstore_cleanup_removes_only_expired_rows(tmp_db):
    tmp_db.insert_appstore_sample("1", 4.0, 100, "2026-08-01T10:00:00")
    tmp_db.insert_appstore_sample("1", 4.1, 101, "2026-09-14T10:00:00")
    tmp_db.upsert_appstore_rollup("1", "2026-08-01T10:00:00", 4.0, 100)
    tmp_db.upsert_appstore_rollup("1", "2026-09-14T10:00:00", 4.1, 101)

    tmp_db.cleanup_appstore_history("2026-09-01T00:00:00", "2026-09-01T00:00:00")

    assert len(tmp_db.query_appstore_samples("1", "2000-01-01T00:00:00")) == 1
    assert len(tmp_db.query_appstore_rollups("1", "2000-01-01T00:00:00")) == 1


def test_parse_app_store_id_or_url():
    from appstore_live.service import parse_app_input

    assert parse_app_input("414478124") == "414478124"
    assert parse_app_input(
        "https://apps.apple.com/cn/app/wechat/id414478124"
    ) == "414478124"


def test_downsample_points_limits_to_300():
    from appstore_live.service import downsample_points

    points = [
        {"t": f"2026-09-14T10:{i:02d}:00", "rating": float(i), "rating_count": i}
        for i in range(60)
    ]
    result = downsample_points(points, max_points=10)

    assert len(result) <= 10
    assert result[-1]["rating_count"] == 59


def test_collection_failure_preserves_history(tmp_db):
    from appstore_live.service import AppStoreLiveService

    service = AppStoreLiveService(db=tmp_db, collector=FakeCollector())
    service.add_app("123", "cn")
    service.collector = FailingCollector()

    try:
        service.collect_app("123")
    except Exception:
        pass

    app = service.get_app("123")
    assert app["last_error"] == "temporary upstream failure"
    assert len(
        tmp_db.query_appstore_samples("123", "2000-01-01T00:00:00")
    ) == 1


def test_add_collect_and_remove_app(tmp_db):
    from appstore_live.service import AppStoreLiveService

    service = AppStoreLiveService(db=tmp_db, collector=FakeCollector())
    service.add_app("123", "cn")
    service.collect_app("123")

    app = service.get_app("123")
    assert app["name"] == "Demo App"
    assert app["last_rating"] == 4.25
    assert len(
        tmp_db.query_appstore_samples("123", "2026-01-01T00:00:00")
    ) == 2

    service.remove_app("123")
    assert service.get_app("123")["active"] == 0


def test_sync_to_registry_is_idempotent(tmp_db):
    from appstore_live.service import AppStoreLiveService

    service = AppStoreLiveService(db=tmp_db, collector=FakeCollector())
    service.add_app("123", "cn")
    service.sync_to_registry("123")
    service.sync_to_registry("123")

    products = tmp_db.list_products(active_only=False)
    assert [p["product_id"] for p in products] == ["appstore:123"]


def test_collect_app_does_not_reactivate_removed_app(tmp_db):
    from appstore_live.service import AppStoreLiveService

    class RemoveDuringCollector(FakeCollector):
        def __init__(self, service):
            self.service = service

        def collect(self, app_id, country="cn"):
            self.service.remove_app(app_id)
            return super().collect(app_id, country)

    service = AppStoreLiveService(db=tmp_db, collector=FakeCollector())
    service.add_app("123", "cn")
    service.collector = RemoveDuringCollector(service)

    service.collect_app("123")

    app = service.get_app("123")
    assert app["active"] == 0
    assert app["last_rating"] == 4.25


def test_overview_uses_window_and_returns_latest(tmp_db, monkeypatch):
    from appstore_live import service as service_module
    from appstore_live.service import AppStoreLiveService

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 9, 14, 10, 0, 30)

    monkeypatch.setattr(service_module, "datetime", FixedDateTime)
    service = AppStoreLiveService(db=tmp_db, collector=FakeCollector())
    service.add_app("123", "cn")
    overview = service.build_overview("1h")

    assert overview["window"] == "1h"
    app = overview["apps"][0]
    assert app["app_id"] == "123"
    assert app["rating"] == 4.25
    assert app["rating_count"] == 123
    assert app["change"] is None
    assert app["stale"] is False
    assert app["points"][0]["rating"] == 4.25
    assert len(app["points"]) <= 300


@pytest.mark.parametrize("window", ["1h", "6h", "24h", "7d"])
def test_overview_window_uses_expected_source_and_limits_points(
    tmp_db, monkeypatch, window
):
    from appstore_live import service as service_module
    from appstore_live.service import AppStoreLiveService, WINDOW_DELTAS

    now = datetime(2026, 9, 14, 12, 0, 0)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(service_module, "datetime", FixedDateTime)
    tmp_db.upsert_appstore_app("123", "cn", "Demo App", None)
    since = now - WINDOW_DELTAS[window]
    step_seconds = WINDOW_DELTAS[window].total_seconds() / 301
    timestamps = [
        (since + timedelta(seconds=step_seconds * index)).isoformat(
            timespec="seconds"
        )
        for index in range(301)
    ]
    for index, timestamp in enumerate(timestamps):
        tmp_db.insert_appstore_sample("123", 4.0, index, timestamp)
        tmp_db.upsert_appstore_rollup("123", timestamp, 1.0, index)

    overview = AppStoreLiveService(
        db=tmp_db, collector=FakeCollector()
    ).build_overview(window)

    assert overview["window"] == window
    points = overview["apps"][0]["points"]
    expected_rating = 4.0 if window in ("1h", "6h") else 1.0
    assert len(points) <= 300
    assert {point["rating"] for point in points} == {expected_rating}


@pytest.mark.parametrize("window", ["", "2h", "30d", "1H"])
def test_overview_rejects_unsupported_window(tmp_db, window):
    from collectors.base import CollectorError
    from appstore_live.service import AppStoreLiveService

    service = AppStoreLiveService(db=tmp_db, collector=FakeCollector())

    with pytest.raises(CollectorError, match="Unsupported window"):
        service.build_overview(window)


def test_overview_returns_only_active_apps(tmp_db, monkeypatch):
    from appstore_live import service as service_module
    from appstore_live.service import AppStoreLiveService

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 9, 14, 12, 0, 0)

    monkeypatch.setattr(service_module, "datetime", FixedDateTime)
    tmp_db.upsert_appstore_app("active", "cn", "Active", None)
    tmp_db.upsert_appstore_app("inactive", "cn", "Inactive", None)
    tmp_db.deactivate_appstore_app("inactive")

    overview = AppStoreLiveService(
        db=tmp_db, collector=FakeCollector()
    ).build_overview("1h")

    assert [app["app_id"] for app in overview["apps"]] == ["active"]


def test_appstore_scheduler_registers_and_removes_jobs(tmp_db):
    from appstore_live.service import AppStoreLiveService
    from webapp.appstore_scheduler import AppStoreLiveScheduler

    service = AppStoreLiveService(db=tmp_db, collector=FakeCollector())
    service.add_app("123", "cn")
    scheduler = AppStoreLiveScheduler(service)

    try:
        scheduler.reload_jobs()
        jobs = {job.id for job in scheduler.scheduler.get_jobs()}
        assert "appstore-live-123" in jobs
        assert "appstore-cleanup" in jobs

        service.remove_app("123")
        scheduler.reload_jobs()
        jobs = {job.id for job in scheduler.scheduler.get_jobs()}
        assert "appstore-live-123" not in jobs
        assert "appstore-cleanup" in jobs
    finally:
        scheduler.shutdown()


def test_appstore_scheduler_job_options(tmp_db):
    from apscheduler.triggers.interval import IntervalTrigger

    from appstore_live.service import AppStoreLiveService
    from webapp.appstore_scheduler import AppStoreLiveScheduler

    service = AppStoreLiveService(db=tmp_db, collector=FakeCollector())
    service.add_app("123", "cn")
    scheduler = AppStoreLiveScheduler(service)

    try:
        scheduler.reload_jobs()
        app_job = scheduler.scheduler.get_job("appstore-live-123")
        cleanup_job = scheduler.scheduler.get_job("appstore-cleanup")

        assert isinstance(app_job.trigger, IntervalTrigger)
        assert app_job.trigger.interval == timedelta(seconds=30)
        assert app_job.max_instances == 1
        assert app_job.coalesce is True

        assert isinstance(cleanup_job.trigger, IntervalTrigger)
        assert cleanup_job.trigger.interval == timedelta(minutes=5)
        assert cleanup_job.max_instances == 1
        assert cleanup_job.coalesce is True
    finally:
        scheduler.shutdown()


def test_appstore_scheduler_cleanup_uses_expected_cutoffs(tmp_db, monkeypatch):
    from appstore_live.service import AppStoreLiveService
    from webapp import appstore_scheduler as scheduler_module
    from webapp.appstore_scheduler import AppStoreLiveScheduler

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 9, 14, 12, 0, 45)

    cutoffs = []
    monkeypatch.setattr(scheduler_module, "datetime", FixedDateTime)
    monkeypatch.setattr(
        tmp_db,
        "cleanup_appstore_history",
        lambda sample_cutoff, rollup_cutoff: cutoffs.append(
            (sample_cutoff, rollup_cutoff)
        ),
    )
    service = AppStoreLiveService(db=tmp_db, collector=FakeCollector())
    scheduler = AppStoreLiveScheduler(service)

    try:
        scheduler._cleanup()
    finally:
        scheduler.shutdown()

    assert cutoffs == [
        ("2026-09-13T12:00:45", "2026-08-15T12:00:45"),
    ]


def test_appstore_scheduler_shutdown_is_idempotent(tmp_db):
    from appstore_live.service import AppStoreLiveService
    from webapp.appstore_scheduler import AppStoreLiveScheduler

    service = AppStoreLiveService(db=tmp_db, collector=FakeCollector())
    scheduler = AppStoreLiveScheduler(service)
    scheduler.reload_jobs()

    scheduler.shutdown()
    scheduler.shutdown()

    assert scheduler.scheduler.running is False
    assert scheduler.scheduler.get_jobs() == []
