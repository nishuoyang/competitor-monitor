"""Web scheduler settings: persisted via SQLite and validated by pure code."""

from __future__ import annotations

from typing import Any

import config
from scheduler.schedule import build_schedule_trigger, parse_clock, schedule_description
from tools.helpers import get_db


def default_schedule_settings() -> dict[str, Any]:
    """Return the environment-backed defaults (used before first UI save)."""
    return {
        "interval_minutes": config.SCHEDULE_INTERVAL_MINUTES,
        "start_now": config.SCHEDULE_START_NOW,
        "start_at": f"{config.SCHEDULE_HOUR:02d}:{config.SCHEDULE_MINUTE:02d}",
        "updated_at": None,
    }


def _description(settings: dict[str, Any]) -> str:
    start_at = None if settings["start_now"] else settings["start_at"]
    return schedule_description(
        settings["interval_minutes"],
        settings["start_now"],
        start_at,
    )


def load_schedule_settings(db: Any | None = None) -> dict[str, Any]:
    """Load persisted settings or return config defaults."""
    db = db or get_db()
    row = db.get_scheduler_settings()
    settings = dict(default_schedule_settings())
    if row:
        settings.update({
            "interval_minutes": int(row["interval_minutes"]),
            "start_now": bool(row["start_now"]),
            "start_at": row["start_at"] or settings["start_at"],
            "updated_at": row["updated_at"],
        })
    settings["description"] = _description(settings)
    return settings


def save_schedule_settings(
    interval_minutes: int,
    start_now: bool,
    start_at: str | None,
    db: Any | None = None,
) -> dict[str, Any]:
    """Validate, persist, and return the effective scheduler settings."""
    interval_minutes = int(interval_minutes)
    start_now = bool(start_now)
    if interval_minutes < 0:
        raise ValueError("interval_minutes must be >= 0")

    db = db or get_db()
    if interval_minutes > 0 and start_now:
        # The fixed clock is only a fallback for when the user later switches
        # back to a fixed anchor, so it may come from the current/default row.
        if start_at:
            hour, minute = parse_clock(start_at)
            start_at = f"{hour:02d}:{minute:02d}"
        else:
            start_at = load_schedule_settings(db)["start_at"]
        effective_start_at = None
    else:
        if not start_at:
            start_at = f"{config.SCHEDULE_HOUR:02d}:{config.SCHEDULE_MINUTE:02d}"
        hour, minute = parse_clock(start_at)
        start_at = f"{hour:02d}:{minute:02d}"
        effective_start_at = start_at

    build_schedule_trigger(interval_minutes, start_now, effective_start_at)
    db.upsert_scheduler_settings(interval_minutes, start_now, start_at)
    settings = load_schedule_settings(db)
    settings["description"] = _description(settings)
    return settings
