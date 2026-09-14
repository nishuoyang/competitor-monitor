"""Sitemap-based product URL discovery."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

from collectors.base import CollectorError
from collectors.web_utils import fetch_text


def discover_sitemap_urls(
    sitemap_url: str,
    url_contains: str | None = None,
    limit: int = 100,
    max_sitemaps: int = 20,
) -> dict[str, Any]:
    """Discover URLs from a sitemap, following nested sitemap indexes."""
    if limit < 1:
        raise ValueError("limit must be >= 1")
    if max_sitemaps < 1:
        raise ValueError("max_sitemaps must be >= 1")

    pending = [sitemap_url]
    seen: set[str] = set()
    urls: list[dict[str, Any]] = []
    sitemaps_fetched = 0
    truncated = False

    while pending and sitemaps_fetched < max_sitemaps:
        current_url = pending.pop(0)
        if current_url in seen:
            continue
        seen.add(current_url)
        root = _parse_sitemap(fetch_text(current_url))
        sitemaps_fetched += 1
        root_name = _local_name(root.tag)

        if root_name == "sitemapindex":
            for child_url in _sitemap_index_urls(root):
                if child_url not in seen:
                    pending.append(child_url)
            continue

        if root_name != "urlset":
            raise CollectorError(
                f"Unsupported sitemap root element: {root_name!r}"
            )

        for row in _urlset_rows(root):
            if url_contains and url_contains not in row["url"]:
                continue
            if len(urls) >= limit:
                truncated = True
                break
            urls.append(row)
        if truncated:
            break

    if pending or (sitemaps_fetched >= max_sitemaps and pending):
        truncated = True

    return {
        "sitemap_url": sitemap_url,
        "urls": urls,
        "count": len(urls),
        "truncated": truncated,
        "sitemaps_fetched": sitemaps_fetched,
    }


def _parse_sitemap(content: str) -> ET.Element:
    try:
        return ET.fromstring(content)
    except ET.ParseError as e:
        raise CollectorError(f"Failed to parse sitemap XML: {e}") from e


def _sitemap_index_urls(root: ET.Element) -> list[str]:
    urls: list[str] = []
    for sitemap in root.iter():
        if _local_name(sitemap.tag) != "sitemap":
            continue
        for child in sitemap:
            if _local_name(child.tag) == "loc" and child.text:
                urls.append(child.text.strip())
    return urls


def _urlset_rows(root: ET.Element) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for url_element in root.iter():
        if _local_name(url_element.tag) != "url":
            continue
        loc: str | None = None
        lastmod: str | None = None
        for child in url_element:
            name = _local_name(child.tag)
            value = (child.text or "").strip() or None
            if name == "loc":
                loc = value
            elif name == "lastmod":
                lastmod = value
        if loc:
            rows.append({"url": loc, "lastmod": lastmod})
    return rows


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]
