"""Tools for feed, sitemap and structured-data product collection."""

from __future__ import annotations

from typing import Any

from collectors.base import create_collector
from collectors.sitemap import discover_sitemap_urls as _discover_sitemap_urls
from tools.collector import store_observation


def collect_feed_price(
    sku: str,
    feed_url: str,
    format: str = "auto",
    store: bool = True,
) -> dict[str, Any]:
    """Collect one SKU's current price from an official product feed.

    Args:
        sku: Product SKU/id present in the feed.
        feed_url: HTTP(S) URL of a CSV, JSON, JSON Lines or XML feed.
        format: "auto", "csv", "json" or "xml".
        store: Persist the observation into raw_data.

    Returns:
        Canonical observation with metric "price".
    """
    obs = create_collector("ecommerce_feed").collect(
        sku=sku,
        feed_url=feed_url,
        format=format,
    )
    return store_observation(obs, store)


def collect_jsonld_price(
    url: str,
    sku: str | None = None,
    store: bool = True,
) -> dict[str, Any]:
    """Collect a product price from schema.org JSON-LD on a product page.

    Args:
        url: HTTP(S) URL of the product detail page.
        sku: Optional stable SKU. When omitted, use JSON-LD sku/gtin/MPN.
        store: Persist the observation into raw_data.

    Returns:
        Canonical observation with metric "price".
    """
    obs = create_collector("ecommerce_jsonld").collect(
        url=url,
        sku=sku,
    )
    return store_observation(obs, store)


def discover_sitemap_urls(
    sitemap_url: str,
    url_contains: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Discover product URLs from a sitemap or nested sitemap index.

    This function does not write raw_data. Call collect_jsonld_price for
    selected product pages after discovery.

    Args:
        sitemap_url: HTTP(S) URL of sitemap.xml or a sitemap index.
        url_contains: Optional substring used to keep matching URLs.
        limit: Maximum number of URLs to return.

    Returns:
        {"sitemap_url", "urls": [{"url", "lastmod"}], "count",
         "truncated", "sitemaps_fetched"}
    """
    return _discover_sitemap_urls(
        sitemap_url=sitemap_url,
        url_contains=url_contains,
        limit=limit,
    )


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "collect_feed_price",
            "description": (
                "Collect one product's current price from an official "
                "CSV/JSON/XML product feed. Prefer this over page scraping "
                "when the merchant publishes a feed."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "sku": {
                        "type": "string",
                        "description": "Product SKU/id present in the feed",
                    },
                    "feed_url": {
                        "type": "string",
                        "description": "HTTP(S) URL of the product feed",
                    },
                    "format": {
                        "type": "string",
                        "enum": ["auto", "csv", "json", "xml"],
                        "description": "Feed format; default auto-detects",
                    },
                    "store": {
                        "type": "boolean",
                        "description": "Persist observation into raw_data (default true)",
                    },
                },
                "required": ["sku", "feed_url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "collect_jsonld_price",
            "description": (
                "Collect a product price from schema.org JSON-LD embedded "
                "in a product detail page. Use after discovering the page "
                "with a sitemap or when a product URL is already known."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "HTTP(S) product detail page URL",
                    },
                    "sku": {
                        "type": "string",
                        "description": "Optional stable SKU if the page omits it",
                    },
                    "store": {
                        "type": "boolean",
                        "description": "Persist observation into raw_data (default true)",
                    },
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "discover_sitemap_urls",
            "description": (
                "Discover product page URLs from sitemap.xml or a nested "
                "sitemap index. This only returns URLs; collect prices by "
                "calling collect_jsonld_price on selected product pages."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "sitemap_url": {
                        "type": "string",
                        "description": "HTTP(S) sitemap or sitemap-index URL",
                    },
                    "url_contains": {
                        "type": "string",
                        "description": "Optional URL substring filter, e.g. /products/",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum URLs to return (default 100)",
                    },
                },
                "required": ["sitemap_url"],
            },
        },
    },
]
