"""Official product feed collector.

Supports CSV, JSON, JSON Lines and XML feeds. The feed is searched for one
SKU so the collector still returns the project's single-observation shape.
"""

from __future__ import annotations

import csv
import io
import json
import xml.etree.ElementTree as ET
from typing import Any

from collectors.base import Collector, CollectorError
from collectors.web_utils import (
    currency_from_text,
    fetch_text,
    parse_price,
)

_SKU_KEYS = ("sku", "id", "product_id", "item_id", "mpn", "gtin", "gtin13")
_TITLE_KEYS = ("title", "name", "product_name")
_PRICE_KEYS = ("price", "sale_price", "current_price", "offers.price")
_CURRENCY_KEYS = ("currency", "currency_code", "pricecurrency", "offers.pricecurrency")
_AVAILABILITY_KEYS = ("availability", "stock", "in_stock", "offers.availability")
_URL_KEYS = ("url", "link", "product_url", "offers.url")
_UPDATED_KEYS = ("updated_at", "updated", "lastmod", "modified")


def parse_product_feed(
    content: str,
    feed_url: str,
    format: str = "auto",
) -> list[dict[str, Any]]:
    """Parse a feed into normalized product rows."""
    feed_format = _detect_format(content, feed_url, format)
    if feed_format == "csv":
        return [
            _normalize_feed_row(row)
            for row in csv.DictReader(io.StringIO(content))
        ]
    if feed_format == "json":
        return [_normalize_feed_row(row) for row in _json_rows(content)]
    return [_normalize_feed_row(row) for row in _xml_rows(content)]


def _detect_format(content: str, feed_url: str, format: str) -> str:
    requested = (format or "auto").strip().lower()
    if requested != "auto":
        if requested not in ("csv", "json", "xml"):
            raise CollectorError(f"Unknown feed format: {format!r}")
        return requested

    path = feed_url.lower().split("?", 1)[0]
    if path.endswith(".csv") or path.endswith(".tsv"):
        return "csv"
    if path.endswith(".json") or path.endswith(".jsonl"):
        return "json"
    if path.endswith(".xml") or path.endswith(".rss"):
        return "xml"

    stripped = content.lstrip()
    if stripped.startswith(("{", "[")):
        return "json"
    if stripped.startswith("<"):
        return "xml"
    return "csv"


def _json_rows(content: str) -> list[dict[str, Any]]:
    try:
        payload = json.loads(content)
    except json.JSONDecodeError:
        rows: list[dict[str, Any]] = []
        for line in content.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as e:
                raise CollectorError(f"Invalid JSON feed: {e}") from e
            if not isinstance(item, dict):
                raise CollectorError("JSON Lines feed entries must be objects")
            rows.append(item)
        return rows

    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if not isinstance(payload, dict):
        raise CollectorError("JSON feed root must be an object or array")

    for key in ("products", "items", "data", "results"):
        value = payload.get(key)
        if isinstance(value, list):
            return [row for row in value if isinstance(row, dict)]
    return [payload]


def _xml_rows(content: str) -> list[dict[str, Any]]:
    try:
        root = ET.fromstring(content)
    except ET.ParseError as e:
        raise CollectorError(f"Invalid XML feed: {e}") from e

    rows: list[dict[str, Any]] = []
    for element in root.iter():
        if _local_name(element.tag) not in ("item", "entry", "product"):
            continue
        row: dict[str, Any] = {}
        for child in element.iter():
            if child is element:
                continue
            value = (child.text or "").strip()
            if not value:
                continue
            key = _local_name(child.tag).lower()
            row.setdefault(key, value)
            currency = child.attrib.get("currency") or child.attrib.get("priceCurrency")
            if currency and "currency" not in row:
                row["currency"] = currency
        if row:
            rows.append(row)
    if not rows:
        raise CollectorError("XML feed contains no item/entry/product elements")
    return rows


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _flatten_dict(
    value: dict[str, Any],
    prefix: str = "",
) -> dict[str, Any]:
    flattened: dict[str, Any] = {}
    for key, item in value.items():
        name = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(item, dict):
            flattened.update(_flatten_dict(item, name))
        else:
            flattened[name] = item
    return flattened


def _lookup(row: dict[str, Any], aliases: tuple[str, ...]) -> Any:
    normalized = {
        str(key).strip().lower(): value
        for key, value in row.items()
    }
    for alias in aliases:
        if alias in normalized and normalized[alias] not in (None, ""):
            return normalized[alias]
    return None


def _normalize_feed_row(row: dict[str, Any]) -> dict[str, Any]:
    flat = _flatten_dict(row)
    sku = _lookup(flat, _SKU_KEYS)
    price_raw = _lookup(flat, _PRICE_KEYS)
    price = parse_price(price_raw)
    if sku in (None, ""):
        raise CollectorError("Feed row is missing a SKU/id field")
    if price is None:
        raise CollectorError(f"Feed row {sku!r} is missing a numeric price")

    return {
        "sku": str(sku),
        "title": _optional_text(_lookup(flat, _TITLE_KEYS)),
        "price": price,
        "currency": (
            _optional_text(_lookup(flat, _CURRENCY_KEYS))
            or currency_from_text(price_raw)
        ),
        "availability": _optional_text(_lookup(flat, _AVAILABILITY_KEYS)),
        "url": _optional_text(_lookup(flat, _URL_KEYS)),
        "updated_at": _optional_text(_lookup(flat, _UPDATED_KEYS)),
    }


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class ProductFeedCollector(Collector):
    """Collect one product's price from an official CSV/JSON/XML feed."""

    source = "ecommerce_feed"

    def collect(
        self,
        sku: str,
        feed_url: str,
        format: str = "auto",
    ) -> dict[str, Any]:
        """Find ``sku`` in the feed and return its current price."""
        rows = parse_product_feed(
            fetch_text(feed_url),
            feed_url,
            format=format,
        )
        product = next(
            (row for row in rows if row["sku"] == str(sku)),
            None,
        )
        if product is None:
            raise CollectorError(
                f"SKU {sku!r} not found in feed {feed_url}"
            )

        obs = self._observation(
            f"ecommerce:{sku}",
            "price",
            product["price"],
        )
        obs["extras"] = {
            "source": "feed",
            "feed_url": feed_url,
            "title": product["title"],
            "currency": product["currency"],
            "availability": product["availability"],
            "url": product["url"],
            "updated_at": product["updated_at"],
        }
        return obs
