"""JSON-LD product collector tests."""

from __future__ import annotations

import pytest

from collectors.base import CollectorError


def test_jsonld_price_and_sku():
    from collectors.jsonld_collector import JsonLdProductCollector

    html = """
    <html><head>
    <script type="application/ld+json">
    {"@type":"Product","sku":"P1001","name":"旗舰版",
     "offers":{"price":"99.90","priceCurrency":"CNY",
               "availability":"https://schema.org/InStock",
               "url":"https://shop.example/p/1001"}}
    </script>
    </head></html>
    """
    obs = JsonLdProductCollector().parse_page(
        html,
        "https://shop.example/p/1001",
    )

    assert obs["product_id"] == "ecommerce:P1001"
    assert obs["metric"] == "price"
    assert obs["value"] == 99.9
    assert obs["extras"]["currency"] == "CNY"
    assert obs["extras"]["availability"] == "InStock"
    assert obs["extras"]["source"] == "jsonld"


def test_jsonld_product_group_uses_group_offer():
    from collectors.jsonld_collector import JsonLdProductCollector

    html = """
    <script type="application/ld+json">
    {"@type":"ProductGroup","productGroupID":"MENS_WOOL_RUNNERS",
     "name":"Men's Wool Runners",
     "offers":{"@type":"Offer","price":110,"priceCurrency":"USD",
               "availability":"https://schema.org/OutOfStock"}}
    </script>
    """
    obs = JsonLdProductCollector().parse_page(
        html,
        "https://www.allbirds.com/products/mens-wool-runners-natural-white",
    )

    assert obs["product_id"] == "ecommerce:MENS_WOOL_RUNNERS"
    assert obs["value"] == 110.0
    assert obs["extras"]["currency"] == "USD"
    assert obs["extras"]["availability"] == "OutOfStock"


def test_jsonld_graph_and_aggregate_offer():
    from collectors.jsonld_collector import JsonLdProductCollector

    html = """
    <script type="application/ld+json">
    {"@graph":[
      {"@type":"WebPage","name":"商品页"},
      {"@type":"Product","gtin13":"1234567890123","name":"专业版",
       "offers":{"@type":"AggregateOffer","lowPrice":"188.00",
                 "priceCurrency":"CNY"}}
    ]}
    </script>
    """
    obs = JsonLdProductCollector().parse_page(
        html,
        "https://shop.example/p/2001",
    )

    assert obs["product_id"] == "ecommerce:1234567890123"
    assert obs["value"] == 188.0


def test_jsonld_uses_explicit_sku_for_url_without_sku():
    from collectors.jsonld_collector import JsonLdProductCollector

    html = """
    <script type="application/ld+json">
    {"@type":"Product","name":"无 SKU","offers":{"price":"66.00","priceCurrency":"CNY"}}
    </script>
    """
    obs = JsonLdProductCollector().parse_page(
        html,
        "https://shop.example/p/3001",
        sku="P3001",
    )

    assert obs["product_id"] == "ecommerce:P3001"
    assert obs["extras"]["sku_source"] == "explicit"


def test_jsonld_explicit_sku_selects_matching_product():
    from collectors.jsonld_collector import JsonLdProductCollector

    html = """
    <script type="application/ld+json">
    [
      {"@type":"Product","sku":"P1001","offers":{"price":"11.00","priceCurrency":"CNY"}},
      {"@type":"Product","sku":"P2001","offers":{"price":"22.00","priceCurrency":"CNY"}}
    ]
    </script>
    """
    obs = JsonLdProductCollector().parse_page(
        html,
        "https://shop.example/p/2001",
        sku="P2001",
    )

    assert obs["product_id"] == "ecommerce:P2001"
    assert obs["value"] == 22.0


def test_jsonld_rejects_page_without_offer():
    from collectors.jsonld_collector import JsonLdProductCollector

    html = """
    <script type="application/ld+json">
    {"@type":"Product","sku":"P1001","name":"没有价格"}
    </script>
    """

    with pytest.raises(CollectorError, match="price"):
        JsonLdProductCollector().parse_page(
            html,
            "https://shop.example/p/1001",
        )


def test_jsonld_collector_fetches_page(monkeypatch):
    from collectors import jsonld_collector as module

    html = """
    <script type="application/ld+json">
    {"@type":"Product","sku":"P1001","offers":{"price":"77.70","priceCurrency":"CNY"}}
    </script>
    """
    monkeypatch.setattr(module, "fetch_text", lambda url: html)

    obs = module.JsonLdProductCollector().collect(
        "https://shop.example/p/1001"
    )

    assert obs["product_id"] == "ecommerce:P1001"
    assert obs["value"] == 77.7
