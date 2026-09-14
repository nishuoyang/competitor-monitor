"""Product feed collector tests."""

from __future__ import annotations

import pytest

from collectors.base import CollectorError


def test_feed_rejects_non_http_url():
    from collectors.web_utils import fetch_text

    with pytest.raises(CollectorError, match="http"):
        fetch_text("file:///etc/passwd")


def test_csv_feed_collects_price():
    from collectors.product_feed_collector import parse_product_feed

    rows = parse_product_feed(
        "sku,title,price,currency,availability,url\n"
        "P1001,旗舰版,99.90,CNY,in_stock,https://shop.example/p/1001\n",
        "https://shop.example/feed.csv",
    )

    assert rows == [
        {
            "sku": "P1001",
            "title": "旗舰版",
            "price": 99.9,
            "currency": "CNY",
            "availability": "in_stock",
            "url": "https://shop.example/p/1001",
            "updated_at": None,
        }
    ]


def test_json_feed_collects_price():
    from collectors.product_feed_collector import parse_product_feed

    rows = parse_product_feed(
        '{"products":[{"id":"P2001","name":"专业版","price":"199.00 CNY"}]}',
        "https://shop.example/feed.json",
    )

    assert rows[0]["sku"] == "P2001"
    assert rows[0]["title"] == "专业版"
    assert rows[0]["price"] == 199.0
    assert rows[0]["currency"] == "CNY"


def test_xml_feed_collects_price():
    from collectors.product_feed_collector import parse_product_feed

    xml = """\
<rss xmlns:g="http://base.google.com/ns/1.0">
  <channel>
    <item>
      <g:id>P3001</g:id>
      <title>企业版</title>
      <g:price>299.00 CNY</g:price>
      <g:availability>in_stock</g:availability>
      <link>https://shop.example/p/3001</link>
    </item>
  </channel>
</rss>
"""
    rows = parse_product_feed(xml, "https://shop.example/feed.xml")

    assert rows[0]["sku"] == "P3001"
    assert rows[0]["price"] == 299.0
    assert rows[0]["currency"] == "CNY"
    assert rows[0]["url"] == "https://shop.example/p/3001"


def test_feed_collector_returns_observation(monkeypatch):
    from collectors import product_feed_collector as module

    monkeypatch.setattr(
        module,
        "fetch_text",
        lambda url: "sku,price,currency\nP1001,88.50,CNY\n",
    )
    obs = module.ProductFeedCollector().collect(
        sku="P1001",
        feed_url="https://shop.example/feed.csv",
    )

    assert obs["product_id"] == "ecommerce:P1001"
    assert obs["metric"] == "price"
    assert obs["value"] == 88.5
    assert obs["extras"]["currency"] == "CNY"
    assert obs["extras"]["source"] == "feed"


def test_feed_collector_rejects_missing_sku(monkeypatch):
    from collectors import product_feed_collector as module

    monkeypatch.setattr(
        module,
        "fetch_text",
        lambda url: "sku,price\nP1001,88.50\n",
    )

    with pytest.raises(CollectorError, match="not found"):
        module.ProductFeedCollector().collect(
            sku="P9999",
            feed_url="https://shop.example/feed.csv",
        )
