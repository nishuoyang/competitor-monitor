"""数据采集工具。每个已注册的采集器对应一个工具。"""

from __future__ import annotations

from typing import Any

import config
from collectors.base import CollectorError, create_collector
from storage.database import Database
from tools import helpers


def store_observation(obs: dict[str, Any], store: bool) -> dict[str, Any]:
    """Validate then persist an observation (P1-5 quality gate).

    Bad remote data (negative prices, missing values, implausible jumps) is
    rejected before it reaches raw_data and traced in ``data_quality``.
    """
    from tools.data_quality import last_numeric_value, validate_observation

    ok, reason = validate_observation(
        obs,
        previous=last_numeric_value(obs["product_id"], obs["metric"]),
        store_quality=True,
    )
    if not ok:
        return {
            "data_quality": "rejected",
            "reason": reason,
            "product_id": obs.get("product_id"),
            "metric": obs.get("metric"),
        }
    if store:
        helpers.get_db().insert_raw(
            obs["product_id"], obs["metric"], obs["value"], obs["collected_at"]
        )
    return obs


def collect_latest_release(
    owner: str, repo: str, store: bool = True
) -> dict[str, Any]:
    """Collect the latest GitHub release of a repository.

    Fetches the newest release via the GitHub REST API and stores it in
    raw_data for later baseline comparison.

    Args:
        owner: GitHub user or organization name (e.g. "facebook").
        repo: repository name (e.g. "react").
        store: whether to persist the observation into raw_data.

    Returns:
        Observation dict:
        {"product_id", "metric", "value", "collected_at", "extras"},
        extras containing release_time, release_notes and html_url.
    """
    obs = create_collector("github").collect(owner=owner, repo=repo)
    return store_observation(obs, store)


def collect_product_price(
    sku: str, source: str = "demo", base_url: str | None = None, store: bool = True
) -> dict[str, Any]:
    """Collect the current price of a product from an e-commerce source.

    Two sources available:
    - "demo" (default): deterministic simulated price, useful for tests and
      demoing the anomaly pipeline.
    - "http": real price from a generic HTTP price endpoint. Requires
      base_url, e.g. "https://catalog.example.com/api" — the endpoint must
      return {"price": <float>, "currency": "..."} at /products/{sku}/price.

    Args:
        sku: product stock-keeping unit (e.g. "P1001").
        source: "demo" or "http".
        base_url: base URL of the price endpoint (required for "http").
        store: whether to persist the observation into raw_data.

    Returns:
        Observation dict with metric "price" (float).
    """
    if source == "http" and not base_url:
        raise CollectorError("source='http' requires base_url")
    if source == "demo":
        obs = create_collector("ecommerce_demo").collect(sku=sku)
    elif source == "http":
        obs = create_collector("ecommerce_http").collect(base_url=base_url or "", sku=sku)
    else:
        raise CollectorError(f"Unknown price source: {source!r}")
    return store_observation(obs, store)


def collect_appstore_rating(app_id: str, country: str = "cn", store: bool = True) -> dict[str, Any]:
    """Collect the average user rating of an App Store app.

    Fetches via the iTunes Search API (no auth key needed) and stores the
    observation in raw_data.

    Args:
        app_id: numeric Apple App Store app ID (e.g. "284882215" for Facebook).
        country: two-letter country code for the iTunes storefront,
            default "cn" (China). Change to "us" for US-only apps.
        store: whether to persist the observation into raw_data.

    Returns:
        Observation dict with metric "rating" (float); extras contain
        rating_count and app_name.
    """
    obs = create_collector("appstore").collect(app_id=app_id, country=country)
    return store_observation(obs, store)


# --- registrations -------------------------------------------------------

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "collect_latest_release",
            "description": (
                "Collect the latest GitHub release of a repository (version, "
                "publish time, release notes). Use this to fetch current "
                "competitor release data."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "owner": {
                        "type": "string",
                        "description": "GitHub user or organization, e.g. facebook",
                    },
                    "repo": {
                        "type": "string",
                        "description": "Repository name, e.g. react",
                    },
                    "store": {
                        "type": "boolean",
                        "description": "Persist observation into raw_data (default true)",
                    },
                },
                "required": ["owner", "repo"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "collect_product_price",
            "description": (
                "Collect the current price of a product. Sources: 'demo' "
                "(deterministic simulated price, for tests) or 'http' (real "
                "price endpoint, requires base_url). Use for e-commerce "
                "competitor price monitoring."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "sku": {
                        "type": "string",
                        "description": "Product stock-keeping unit, e.g. P1001",
                    },
                    "source": {
                        "type": "string",
                        "enum": ["demo", "http"],
                        "description": "Price source: demo (simulated) or http (real endpoint)",
                    },
                    "base_url": {
                        "type": "string",
                        "description": "Base URL of the price endpoint (required when source=http)",
                    },
                    "store": {
                        "type": "boolean",
                        "description": "Persist observation into raw_data (default true)",
                    },
                },
                "required": ["sku"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "collect_appstore_rating",
            "description": (
                "Collect the current average App Store rating of an app "
                "(0-5 stars) via the iTunes Search API. Use for mobile "
                "competitor rating monitoring."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "app_id": {
                        "type": "string",
                        "description": "Apple App Store numeric app ID, e.g. 284882215",
                    },
                    "country": {
                        "type": "string",
                        "description": "Two-letter country code for the iTunes storefront (default cn)",
                    },
                    "store": {
                        "type": "boolean",
                        "description": "Persist observation into raw_data (default true)",
                    },
                },
                "required": ["app_id"],
            },
        },
    },
]
