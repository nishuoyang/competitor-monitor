from __future__ import annotations

import math
import re
from datetime import datetime, timedelta
from typing import Any

from collectors.base import CollectorError, create_collector
from tools import helpers, registry as registry_tools

MAX_POINTS = 300
STALE_AFTER_SECONDS = 75
WINDOW_DELTAS = {
    "1h": timedelta(hours=1),
    "6h": timedelta(hours=6),
    "24h": timedelta(days=1),
    "7d": timedelta(days=7),
}

_APP_ID_RE = re.compile(r"/id(\d+)(?:[/?]|$)", re.IGNORECASE)
_COUNTRY_RE = re.compile(r"^[a-z]{2}$")


class AppStoreInputError(ValueError):
    pass


def parse_app_input(value: str) -> str:
    text = (value or "").strip()
    if text.isascii() and text.isdigit():
        return text
    match = _APP_ID_RE.search(text)
    if match:
        return match.group(1)
    raise AppStoreInputError("请输入 Apple 数字 App ID 或合法 App Store 链接")


def normalize_country(country: str) -> str:
    value = (country or "").strip().lower()
    if not _COUNTRY_RE.fullmatch(value):
        raise AppStoreInputError("国家/地区必须是两位小写字母，如 cn / us")
    return value


def downsample_points(
    points: list[dict[str, Any]], max_points: int = 300
) -> list[dict[str, Any]]:
    if len(points) <= max_points:
        return points
    bucket_size = math.ceil(len(points) / max_points)
    out: list[dict[str, Any]] = []
    for start in range(0, len(points), bucket_size):
        bucket = points[start:start + bucket_size]
        ratings = [float(point["rating"]) for point in bucket]
        out.append({
            "t": bucket[0]["t"],
            "rating": round(sum(ratings) / len(ratings), 4),
            "rating_count": bucket[-1].get("rating_count"),
        })
    return out


class AppStoreLiveService:
    def __init__(self, db=None, collector=None) -> None:
        self.db = db or helpers.get_db()
        self.collector = collector or create_collector("appstore")

    def get_app(self, app_id: str) -> dict[str, Any] | None:
        return self.db.get_appstore_app(app_id)

    def list_active_app_ids(self) -> list[str]:
        return [
            row["app_id"]
            for row in self.db.list_appstore_apps(active_only=True)
        ]

    def public_app(self, app: dict[str, Any]) -> dict[str, Any]:
        return {
            **app,
            "rating": app.get("last_rating"),
            "rating_count": app.get("last_rating_count"),
        }

    def add_app(self, value: str, country: str) -> dict[str, Any]:
        app_id = parse_app_input(value)
        country = normalize_country(country)
        obs = self.collector.collect(app_id=app_id, country=country)
        extras = obs.get("extras") or {}
        self.db.upsert_appstore_app(
            app_id,
            country,
            extras.get("app_name") or f"App {app_id}",
            extras.get("icon_url"),
        )
        self._persist_observation(app_id, obs)
        return self.public_app(self.get_app(app_id))

    def collect_app(self, app_id: str) -> dict[str, Any]:
        app = self.get_app(app_id)
        if not app or not app["active"]:
            raise CollectorError(f"App Store app is not active: {app_id}")
        try:
            obs = self.collector.collect(app_id=app_id, country=app["country"])
        except Exception as exc:
            now = datetime.now().isoformat(timespec="seconds")
            self.db.mark_appstore_error(app_id, str(exc), now)
            raise
        self._persist_observation(app_id, obs)
        return obs

    def _persist_observation(self, app_id: str, obs: dict[str, Any]) -> None:
        collected_at = obs["collected_at"]
        rating = float(obs["value"])
        extras = obs.get("extras") or {}
        count = extras.get("rating_count")
        self.db.insert_appstore_sample(app_id, rating, count, collected_at)
        self.db.upsert_appstore_rollup(
            app_id,
            _bucket_start(collected_at),
            rating,
            count,
        )
        self.db.mark_appstore_success(
            app_id,
            rating,
            count,
            collected_at,
            extras.get("app_name"),
            extras.get("icon_url"),
        )

    def remove_app(self, app_id: str) -> None:
        self.db.deactivate_appstore_app(app_id)

    def sync_to_registry(self, app_id: str) -> dict[str, Any]:
        app = self.get_app(app_id)
        if not app:
            raise CollectorError(f"App Store app not found: {app_id}")
        return registry_tools.register_product(
            f"appstore:{app_id}",
            "appstore",
            "rating",
            {"app_id": app_id, "country": app["country"]},
        )

    def build_overview(self, window: str = "1h") -> dict[str, Any]:
        if window not in WINDOW_DELTAS:
            raise CollectorError(f"Unsupported window: {window}")
        now = datetime.now()
        since = (now - WINDOW_DELTAS[window]).isoformat(timespec="seconds")
        apps = []
        for app in self.db.list_appstore_apps(active_only=True):
            if window in ("1h", "6h"):
                raw = self.db.query_appstore_samples(app["app_id"], since)
                source = [
                    {
                        "t": row["collected_at"],
                        "rating": row["rating"],
                        "rating_count": row["rating_count"],
                    }
                    for row in raw
                ]
            else:
                raw = self.db.query_appstore_rollups(app["app_id"], since)
                source = [
                    {
                        "t": row["bucket_start"],
                        "rating": row["last_rating"],
                        "rating_count": row["last_rating_count"],
                    }
                    for row in raw
                ]
            points = downsample_points(source, MAX_POINTS)
            change = None
            if len(points) >= 2:
                change = round(points[-1]["rating"] - points[0]["rating"], 4)
            apps.append({
                **self.public_app(app),
                "change": change,
                "stale": _is_stale(app.get("last_collected_at"), now),
                "points": points,
            })
        return {"window": window, "apps": apps}


def _bucket_start(iso_value: str) -> str:
    dt = datetime.fromisoformat(iso_value)
    minute = (dt.minute // 5) * 5
    return dt.replace(minute=minute, second=0, microsecond=0).isoformat(
        timespec="seconds"
    )


def _is_stale(last_collected_at: str | None, now: datetime) -> bool:
    if not last_collected_at:
        return True
    delta = now - datetime.fromisoformat(last_collected_at)
    return delta.total_seconds() > STALE_AFTER_SECONDS
