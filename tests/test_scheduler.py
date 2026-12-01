"""Scheduler interval precision tests."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest


def test_run_daily_check_auto_approves_critical(tmp_db, monkeypatch):
    from scheduler import job

    calls = {}

    class FakeApprovalProvider:
        def confirm(self, alerts):
            calls["alerts"] = alerts
            return "approved"

    class FakeAgent:
        def __init__(self):
            self.approval_provider = FakeApprovalProvider()

        def run(self, task, product_id=None):
            return "paused", [{"severity": "critical", "alert_id": 1}]

        def resume(self, decision):
            calls["decision"] = decision
            return "completed"

    monkeypatch.setattr(job, "Agent", FakeAgent)

    result = job.run_daily_check(
        {
            "product_id": "ecommerce:P1",
            "source": "ecommerce_demo",
            "metric": "price",
            "args": {},
        }
    )

    assert calls["decision"] is True
    assert calls["alerts"] == [{"severity": "critical", "alert_id": 1}]
    assert result == "completed"


def test_interval_trigger_step_is_exact_minutes():
    from apscheduler.triggers.interval import IntervalTrigger
    from scheduler.schedule import build_schedule_trigger

    trigger = build_schedule_trigger(
        interval_minutes=10,
        start_at="09:00",
        now=datetime(2026, 9, 7, 8, 30),
    )
    assert isinstance(trigger, IntervalTrigger)
    assert trigger.interval == timedelta(minutes=10)


def test_fixed_anchor_before_start_uses_same_day_clock():
    from scheduler.schedule import interval_start_date

    start = interval_start_date(
        interval_minutes=10,
        start_now=False,
        start_at="09:00",
        now=datetime(2026, 9, 7, 8, 30),
    )
    assert start == datetime(2026, 9, 7, 9, 0)


def test_fixed_anchor_after_start_aligns_to_next_interval():
    from scheduler.schedule import interval_start_date

    start = interval_start_date(
        interval_minutes=10,
        start_now=False,
        start_at="09:00",
        now=datetime(2026, 9, 7, 10, 5),
    )
    assert start == datetime(2026, 9, 7, 10, 10)


def test_start_now_uses_current_minute():
    from scheduler.schedule import interval_start_date

    start = interval_start_date(
        interval_minutes=10,
        start_now=True,
        start_at=None,
        now=datetime(2026, 9, 7, 10, 5, 42),
    )
    assert start == datetime(2026, 9, 7, 10, 5, 0)


def test_zero_interval_keeps_daily_cron():
    from apscheduler.triggers.cron import CronTrigger
    from scheduler.schedule import build_schedule_trigger

    trigger = build_schedule_trigger(
        interval_minutes=0,
        start_at="07:45",
        now=datetime(2026, 9, 7, 8, 30),
    )
    assert isinstance(trigger, CronTrigger)


def test_config_defaults_apply_when_options_not_passed(monkeypatch):
    import config
    from apscheduler.triggers.interval import IntervalTrigger
    from scheduler.schedule import build_schedule_trigger

    monkeypatch.setattr(config, "SCHEDULE_INTERVAL_MINUTES", 15)
    trigger = build_schedule_trigger()
    assert isinstance(trigger, IntervalTrigger)
    assert trigger.interval == timedelta(minutes=15)


def test_invalid_clock_rejected():
    from scheduler.schedule import parse_clock

    with pytest.raises(ValueError):
        parse_clock("25:00")
    with pytest.raises(ValueError):
        parse_clock("9:60")


def test_web_scheduler_registers_interval_job(tmp_db):
    from types import SimpleNamespace

    from apscheduler.triggers.interval import IntervalTrigger
    from tools.helpers import get_db
    from webapp.scheduler_web import build_web_scheduler

    get_db().upsert_product("ecommerce:P1", "ecommerce_demo", {}, "price")
    runner = SimpleNamespace(submit_check=lambda task, product_id=None, hitl_policy="web_queue": None)
    sched = build_web_scheduler(
        runner,
        interval_minutes=10,
        start_now=True,
    )
    try:
        jobs = sched.get_jobs()
        assert len(jobs) == 1
        assert isinstance(jobs[0].trigger, IntervalTrigger)
        assert jobs[0].trigger.interval == timedelta(minutes=10)
    finally:
        sched.shutdown(wait=False)


def test_web_scheduler_reload_switches_trigger(tmp_db):
    from types import SimpleNamespace

    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger
    from tools.helpers import get_db
    from webapp.schedule_store import save_schedule_settings
    from webapp.scheduler_web import apply_web_schedule, build_web_scheduler

    get_db().upsert_product("ecommerce:P1", "ecommerce_demo", {}, "price")
    runner = SimpleNamespace(submit_check=lambda task, product_id=None, hitl_policy="web_queue": None)
    sched = build_web_scheduler(runner)
    try:
        assert isinstance(sched.get_jobs()[0].trigger, CronTrigger)
        settings = save_schedule_settings(
            interval_minutes=20,
            start_now=True,
            start_at="09:00",
        )
        apply_web_schedule(sched, runner, settings)
        jobs = sched.get_jobs()
        assert len(jobs) == 1
        assert isinstance(jobs[0].trigger, IntervalTrigger)
        assert jobs[0].trigger.interval == timedelta(minutes=20)
    finally:
        sched.shutdown(wait=False)


def test_cli_interval_flags(monkeypatch):
    import main

    monkeypatch.setattr("sys.argv", ["main.py", "--schedule", "--interval-minutes", "5", "--start-now"])
    args = main.parse_args()
    assert args.interval_minutes == 5
    assert args.start_now is True
