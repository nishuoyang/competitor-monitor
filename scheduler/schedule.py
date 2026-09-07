"""Shared schedule policy for the CLI and Web APScheduler loops.

The scheduler keeps the original daily-cron mode when
``SCHEDULE_INTERVAL_MINUTES`` is 0, and switches to an exact-minute
``IntervalTrigger`` when it is positive.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from math import ceil

from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

import config


def parse_clock(value: str) -> tuple[int, int]:
    """Parse an HH:MM clock value into an (hour, minute) tuple."""
    try:
        hour_text, minute_text = value.strip().split(":", 1)
        hour = int(hour_text)
        minute = int(minute_text)
    except (ValueError, AttributeError) as exc:
        raise ValueError("start time must use HH:MM, e.g. 09:30") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("start time must be between 00:00 and 23:59")
    return hour, minute


def format_clock(start_at: str | None = None) -> str:
    """Return the configured fixed clock time as HH:MM."""
    hour, minute = _clock_values(start_at)
    return f"{hour:02d}:{minute:02d}"


def _clock_values(start_at: str | None = None) -> tuple[int, int]:
    if start_at is not None:
        return parse_clock(start_at)
    return config.SCHEDULE_HOUR, config.SCHEDULE_MINUTE


def interval_start_date(
    interval_minutes: int,
    start_now: bool,
    start_at: str | None = None,
    now: datetime | None = None,
) -> datetime:
    """Resolve the IntervalTrigger start date with minute alignment.

    ``start_now`` anchors on the current minute. A fixed clock anchors on
    today's HH:MM (or the next aligned interval when that time has passed),
    so a 10-minute schedule started at 10:05 with a 09:00 anchor first
    fires at 10:10.
    """
    if interval_minutes <= 0:
        raise ValueError("interval_minutes must be a positive integer")
    if start_at is not None and start_now:
        raise ValueError("start_now and start_at are mutually exclusive")

    current = now or datetime.now()
    if start_now:
        return current.replace(second=0, microsecond=0)

    hour, minute = _clock_values(start_at)
    anchor = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    elapsed_seconds = max((current - anchor).total_seconds(), 0)
    periods = ceil(elapsed_seconds / (interval_minutes * 60))
    return anchor + timedelta(minutes=periods * interval_minutes)


def build_schedule_trigger(
    interval_minutes: int | None = None,
    start_now: bool | None = None,
    start_at: str | None = None,
    now: datetime | None = None,
) -> CronTrigger | IntervalTrigger:
    """Build the cron or interval trigger shared by CLI and Web modes."""
    if interval_minutes is None:
        interval_minutes = config.SCHEDULE_INTERVAL_MINUTES
    if start_now is None:
        start_now = config.SCHEDULE_START_NOW
    if start_at is not None and start_now:
        raise ValueError("start_now and start_at are mutually exclusive")
    if interval_minutes < 0:
        raise ValueError("interval_minutes must be >= 0")

    if interval_minutes:
        start_date = interval_start_date(interval_minutes, bool(start_now), start_at, now)
        return IntervalTrigger(minutes=interval_minutes, start_date=start_date)
    hour, minute = _clock_values(start_at)
    return CronTrigger(hour=hour, minute=minute)


def schedule_description(
    interval_minutes: int | None = None,
    start_now: bool | None = None,
    start_at: str | None = None,
) -> str:
    """Human-readable schedule summary used by CLI/Web startup logs."""
    if interval_minutes is None:
        interval_minutes = config.SCHEDULE_INTERVAL_MINUTES
    if start_now is None:
        start_now = config.SCHEDULE_START_NOW

    if interval_minutes:
        if interval_minutes % (24 * 60) == 0:
            label = f"{interval_minutes // (24 * 60)}d"
        elif interval_minutes % 60 == 0:
            label = f"{interval_minutes // 60}h"
        else:
            label = f"{interval_minutes}m"
        anchor = "scheduler start minute" if start_now else f"{format_clock(start_at)} local time"
        return f"every {label} starting at {anchor}"
    return f"daily at {format_clock(start_at)}"
