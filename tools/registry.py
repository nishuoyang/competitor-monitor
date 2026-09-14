"""产品注册表 —— 记录调度器监控哪些产品、以何种方式监控。

注册表把"监控什么"（数据库表）与"agent 如何运行"（任务消息）解耦。
调度器遍历注册表，为每个产品构建巡检任务，而不是维护固定的仓库列表。
"""

from __future__ import annotations

import json
from typing import Any

from tools import helpers


def _normalize_product_id(product_id: str, source: str) -> str:
    """Canonicalise a registry product_id.

    The github collector always emits ``github:owner/repo``. A registry row
    registered as bare ``owner/repo`` therefore diverges from the raw_data /
    alerts / notification history for the same repo, and shows up under a
    different id in the console. Only the github case is rewritten — other
    sources keep free-form ids because their grouping prefix cannot be
    inferred from the id alone.
    """
    pid = (product_id or "").strip()
    if not pid:
        raise ValueError("product_id 不能为空")
    if source == "github" and ":" not in pid:
        return f"github:{pid}"
    return pid


def register_product(
    product_id: str,
    source: str,
    metric: str,
    args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Register a product for scheduled monitoring.

    Args:
        product_id: unique id, e.g. "github:facebook/react" or "ecommerce:P1001".
        source: collector source name (github, ecommerce_demo, ecommerce_http,
            ecommerce_feed, ecommerce_jsonld, appstore). Unknown sources are
            rejected.
        metric: metric to monitor, e.g. "latest_version", "price", "rating".
        args: collector keyword arguments (e.g. {"owner": "facebook", "repo": "react"}).

    Returns:
        {"registered": True, "product_id", "source", "metric", "args"}
    """
    from collectors.base import create_collector

    # Validate the source before persisting.
    create_collector(source)

    product_id = _normalize_product_id(product_id, source)
    db = helpers.get_db()
    db.upsert_product(product_id, source, args or {}, metric)
    return {
        "registered": True,
        "product_id": product_id,
        "source": source,
        "metric": metric,
        "args": args or {},
    }


def list_products(active_only: bool = True) -> dict[str, Any]:
    """List registered products and their monitoring config.

    Args:
        active_only: only list products the scheduler actively monitors.

    Returns:
        {"products": [{"product_id", "source", "args", "metric", "active"}]}
    """
    rows = helpers.get_db().list_products(active_only)
    return {"products": rows, "count": len(rows)}


def unregister_product(product_id: str) -> dict[str, Any]:
    """Pause monitoring for a product (keeps history in DB).

    Args:
        product_id: product to stop monitoring.

    Returns:
        {"deactivated": True, "product_id": product_id}
    """
    helpers.get_db().deactivate_product(product_id)
    return {"deactivated": True, "product_id": product_id}


# --- registrations -------------------------------------------------------

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "register_product",
            "description": (
                "Register a product for scheduled monitoring. Specify the "
                "collector source, metric, and source args. Use when the "
                "task asks to start tracking a new competitor."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {
                        "type": "string",
                        "description": 'Unique id, e.g. "github:facebook/react"',
                    },
                    "source": {
                        "type": "string",
                        "enum": [
                            "github",
                            "ecommerce_demo",
                            "ecommerce_http",
                            "ecommerce_feed",
                            "ecommerce_jsonld",
                            "appstore",
                        ],
                        "description": "Collector source name",
                    },
                    "metric": {
                        "type": "string",
                        "description": "Metric to monitor, e.g. latest_version / price / rating",
                    },
                    "args": {
                        "type": "object",
                        "description": "Collector args, e.g. {\"owner\": \"facebook\", \"repo\": \"react\"}",
                    },
                },
                "required": ["product_id", "source", "metric"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_products",
            "description": (
                "List registered products with their monitoring config "
                "(source, metric, args). Use to see what is being tracked."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "active_only": {
                        "type": "boolean",
                        "description": "Only active products (default true)",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "unregister_product",
            "description": (
                "Pause monitoring for a product (keeps its history in the "
                "DB). Use when the task asks to stop tracking a competitor."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {
                        "type": "string",
                        "description": "Product to stop monitoring, e.g. github:facebook/react",
                    },
                },
                "required": ["product_id"],
            },
        },
    },
]
