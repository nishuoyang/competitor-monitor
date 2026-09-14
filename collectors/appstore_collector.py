"""App Store 采集器 —— 拉取 iOS 应用的当前评分。

数据源：iTunes Search API，端点 ``GET https://itunes.apple.com/lookup?id={app_id}``
（无需鉴权密钥）。

产出指标：
    - ``rating``:   平均用户评分（0.0 - 5.0，float）
    - ``rating_count``: 评分总数（int）
"""

from __future__ import annotations

from typing import Any

import requests
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from collectors.base import Collector, CollectorError

_LOOKUP = "https://itunes.apple.com/lookup?id={app_id}&country={country}"


class AppStoreCollector(Collector):
    """Collects the current App Store rating of an app via iTunes Search API."""

    source = "appstore"

    def collect(self, app_id: str, country: str = "cn") -> dict[str, Any]:
        """Fetch the current average rating of an iOS app.

        Args:
            app_id: numeric Apple App Store app ID (e.g. "284882215" for Facebook).
            country: two-letter country code for the iTunes storefront
                (default "cn" — China). Change to "us" for US-only apps.

        Returns:
            Observation dict with metric "rating" (float). The rating count
            is attached as an extra for context.
        """
        product_id = f"appstore:{app_id}"
        url = _LOOKUP.format(app_id=app_id, country=country)
        try:
            data = self._get_json(url)
        except requests.RequestException as e:
            raise CollectorError(f"iTunes API request failed for {product_id}: {e}") from e

        results = data.get("results") or []
        if not results:
            raise CollectorError(f"iTunes lookup for {product_id} returned no results")

        rating = results[0].get("averageUserRating")
        if rating is None:
            raise CollectorError(f"iTunes result for {product_id} has no averageUserRating")

        obs = self._observation(product_id, "rating", float(rating))
        obs["extras"] = {
            "rating_count": results[0].get("userRatingCount"),
            "app_name": results[0].get("trackName"),
            "icon_url": results[0].get("artworkUrl100"),
            "country": country,
        }
        return obs

    @retry(
        reraise=True,
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        retry=retry_if_exception_type((requests.RequestException,)),
    )
    def _get_json(self, url: str) -> dict[str, Any]:
        """GET with tenacity exponential backoff (3 attempts max)."""
        resp = requests.get(url, headers={"User-Agent": "competitor-monitor"}, timeout=15)
        resp.raise_for_status()
        return resp.json()
