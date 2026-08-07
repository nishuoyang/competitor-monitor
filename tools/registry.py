"""Product registry — which products the scheduler monitors and how.

The registry decouples "what to monitor" (DB table) from "how the agent
runs" (task message). The scheduler iterates the registry and builds a
per-product check task instead of a fixed repo list.
"""

from __future__ import annotations

import json
from typing import Any

from tools import helpers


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
            appstore). Unknown sources are rejected.
        metric: metric to monitor, e.g. "latest_version", "price", "rating".
        args: collector keyword arguments (e.g. {"owner": "facebook", "repo": "react"}).

    Returns:
        {"registered": True, "product_id", "source", "metric", "args"}
    """
    from collectors.base import create_collector

    # Validate the source before persisting.
    create_collector(source)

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
                        "enum": ["github", "ecommerce_demo", "ecommerce_http", "appstore"],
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
]
