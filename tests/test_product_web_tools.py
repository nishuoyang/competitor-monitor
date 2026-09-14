"""Tool-level tests for product web collectors."""

from __future__ import annotations


def test_feed_tool_stores_observation(monkeypatch, tmp_db):
    from collectors import product_feed_collector
    from tools import product_web

    monkeypatch.setattr(
        product_feed_collector,
        "fetch_text",
        lambda url: "sku,price,currency\nP1001,88.50,CNY\n",
    )

    obs = product_web.collect_feed_price(
        "P1001",
        "https://shop.example/feed.csv",
    )

    rows = tmp_db.query_raw("ecommerce:P1001", "price", 30)
    assert len(rows) == 1
    assert rows[0]["value"] == obs["value"] == 88.5


def test_jsonld_tool_stores_observation(monkeypatch, tmp_db):
    from collectors import jsonld_collector
    from tools import product_web

    html = """
    <script type="application/ld+json">
    {"@type":"Product","sku":"P1001","offers":{"price":"66.00","priceCurrency":"CNY"}}
    </script>
    """
    monkeypatch.setattr(jsonld_collector, "fetch_text", lambda url: html)

    obs = product_web.collect_jsonld_price("https://shop.example/p/1001")

    rows = tmp_db.query_raw("ecommerce:P1001", "price", 30)
    assert len(rows) == 1
    assert rows[0]["value"] == obs["value"] == 66.0


def test_product_web_tool_specs_are_registered():
    from tools.product_web import TOOL_SPECS

    names = {spec["function"]["name"] for spec in TOOL_SPECS}
    assert names == {
        "collect_feed_price",
        "collect_jsonld_price",
        "discover_sitemap_urls",
    }


def test_product_web_tools_are_visible_to_agent():
    from agent.core import _TOOL_FUNCTIONS, _build_tools

    names = {spec["function"]["name"] for spec in _build_tools()}
    assert {
        "collect_feed_price",
        "collect_jsonld_price",
        "discover_sitemap_urls",
    } <= names
    assert {
        "collect_feed_price",
        "collect_jsonld_price",
        "discover_sitemap_urls",
    } <= set(_TOOL_FUNCTIONS)
