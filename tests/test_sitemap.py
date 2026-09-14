"""Sitemap discovery tests."""

from __future__ import annotations

import pytest

from collectors.base import CollectorError


def test_sitemap_filters_product_urls(monkeypatch):
    from collectors.sitemap import discover_sitemap_urls

    xml = """\
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>https://shop.example/products/P1001</loc>
    <lastmod>2026-09-14T08:00:00+08:00</lastmod>
  </url>
  <url><loc>https://shop.example/about</loc></url>
</urlset>
"""
    monkeypatch.setattr("collectors.sitemap.fetch_text", lambda url: xml)

    result = discover_sitemap_urls(
        "https://shop.example/sitemap.xml",
        url_contains="/products/",
    )

    assert result["count"] == 1
    assert result["urls"] == [
        {
            "url": "https://shop.example/products/P1001",
            "lastmod": "2026-09-14T08:00:00+08:00",
        }
    ]


def test_sitemap_index_recurses(monkeypatch):
    from collectors import sitemap

    pages = {
        "https://shop.example/sitemap.xml": """\
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://shop.example/products-1.xml</loc></sitemap>
  <sitemap><loc>https://shop.example/products-2.xml</loc></sitemap>
</sitemapindex>
""",
        "https://shop.example/products-1.xml": """\
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://shop.example/products/P1</loc></url>
</urlset>
""",
        "https://shop.example/products-2.xml": """\
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://shop.example/products/P2</loc></url>
</urlset>
""",
    }
    monkeypatch.setattr(sitemap, "fetch_text", lambda url: pages[url])

    result = sitemap.discover_sitemap_urls("https://shop.example/sitemap.xml")

    assert [row["url"] for row in result["urls"]] == [
        "https://shop.example/products/P1",
        "https://shop.example/products/P2",
    ]
    assert result["sitemaps_fetched"] == 3


def test_sitemap_limit_marks_truncated(monkeypatch):
    from collectors import sitemap

    xml = """\
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://shop.example/products/P1</loc></url>
  <url><loc>https://shop.example/products/P2</loc></url>
</urlset>
"""
    monkeypatch.setattr(sitemap, "fetch_text", lambda url: xml)

    result = sitemap.discover_sitemap_urls(
        "https://shop.example/sitemap.xml",
        limit=1,
    )

    assert result["count"] == 1
    assert result["truncated"] is True


def test_sitemap_rejects_invalid_xml(monkeypatch):
    from collectors import sitemap

    monkeypatch.setattr(sitemap, "fetch_text", lambda url: "<not-xml")

    with pytest.raises(CollectorError, match="parse"):
        sitemap.discover_sitemap_urls("https://shop.example/sitemap.xml")
