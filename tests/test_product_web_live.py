"""Live network checks for feed, sitemap and JSON-LD collectors.

These tests are skipped by default. Run them with ``pytest -m network`` when
you want to verify the collectors against current public web data.
"""

from __future__ import annotations

import pytest


pytestmark = pytest.mark.network


@pytest.mark.parametrize(
    ("feed_url", "sku", "expected_value", "currency"),
    [
        (
            "https://cdn.jsdelivr.net/gh/zeus-bethen1/"
            "n1-feeds@main/meta_feed_en.csv",
            "117",
            9.9,
            "EUR",
        ),
        (
            "https://cdn.jsdelivr.net/gh/patoliyapm-dev/"
            "sample-product-feeds@main/products_small_nested.json",
            "SMX-H100",
            79.99,
            "USD",
        ),
        (
            "https://cdn.jsdelivr.net/gh/zeus-bethen1/"
            "n1-feeds@main/google_feed_en.xml",
            "117",
            9.9,
            "EUR",
        ),
    ],
)
def test_product_feed_live(feed_url, sku, expected_value, currency):
    from collectors.product_feed_collector import ProductFeedCollector

    obs = ProductFeedCollector().collect(
        sku=sku,
        feed_url=feed_url,
    )

    assert obs["product_id"] == f"ecommerce:{sku}"
    assert obs["value"] == expected_value
    assert obs["extras"]["currency"] == currency


def test_sitemap_live():
    from collectors.sitemap import discover_sitemap_urls

    result = discover_sitemap_urls(
        "https://www.allbirds.com/sitemap.xml",
        url_contains="/products/",
        limit=1,
    )

    assert result["count"] == 1
    assert result["urls"][0]["url"].startswith(
        "https://www.allbirds.com/products/"
    )


def test_jsonld_live():
    from collectors.jsonld_collector import JsonLdProductCollector
    from collectors.sitemap import discover_sitemap_urls

    result = discover_sitemap_urls(
        "https://www.allbirds.com/sitemap.xml",
        url_contains="/products/",
        limit=1,
    )
    obs = JsonLdProductCollector().collect(result["urls"][0]["url"])

    assert obs["product_id"].startswith("ecommerce:")
    assert obs["value"] > 0
    assert obs["extras"]["currency"]
