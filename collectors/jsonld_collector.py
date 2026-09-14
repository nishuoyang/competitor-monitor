"""Product page collector backed by schema.org JSON-LD."""

from __future__ import annotations

import hashlib
import json
from html.parser import HTMLParser
from typing import Any, Iterator

from collectors.base import Collector, CollectorError
from collectors.web_utils import fetch_text, parse_price


class _JsonLdScriptParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.scripts: list[str] = []
        self._capturing = False
        self._chunks: list[str] = []

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        if tag.lower() != "script":
            return
        attr_map = {
            key.lower(): (value or "")
            for key, value in attrs
        }
        script_type = attr_map.get("type", "").split(";", 1)[0].strip().lower()
        if script_type == "application/ld+json":
            self._capturing = True
            self._chunks = []

    def handle_data(self, data: str) -> None:
        if self._capturing:
            self._chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._capturing:
            self.scripts.append("".join(self._chunks).strip())
            self._capturing = False
            self._chunks = []


def extract_jsonld_products(html: str) -> list[dict[str, Any]]:
    """Extract Product or ProductGroup objects from valid JSON-LD scripts."""
    parser = _JsonLdScriptParser()
    parser.feed(html)

    products: list[dict[str, Any]] = []
    for script in parser.scripts:
        try:
            payload = json.loads(script)
        except json.JSONDecodeError:
            continue
        products.extend(_iter_products(payload))
    return products


def _iter_products(payload: Any) -> Iterator[dict[str, Any]]:
    if isinstance(payload, list):
        for item in payload:
            yield from _iter_products(item)
        return
    if not isinstance(payload, dict):
        return

    graph = payload.get("@graph")
    if graph is not None:
        yield from _iter_products(graph)

    object_type = payload.get("@type")
    types = object_type if isinstance(object_type, list) else [object_type]
    if any(str(item).lower() in ("product", "productgroup") for item in types):
        yield payload


def _select_product_offer(
    products: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    for product in products:
        offers = product.get("offers")
        candidates = offers if isinstance(offers, list) else [offers]
        for offer in candidates:
            if isinstance(offer, dict) and _offer_price(offer) is not None:
                return product, offer
        if _offer_price(product) is not None:
            return product, product
    raise CollectorError("JSON-LD Product/ProductGroup has no numeric price offer")


def _offer_price(offer: dict[str, Any]) -> float | None:
    for key in ("price", "lowPrice", "highPrice"):
        value = parse_price(offer.get(key))
        if value is not None:
            return value
    return None


def _resolved_sku(
    product: dict[str, Any],
    url: str,
    explicit_sku: str | None,
) -> tuple[str, str]:
    if explicit_sku:
        return str(explicit_sku), "explicit"
    for key in ("sku", "mpn", "gtin13", "gtin", "productID", "productGroupID"):
        value = product.get(key)
        if value not in (None, ""):
            return str(value), key
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]
    return f"url-{digest}", "url"


def _product_matches_sku(product: dict[str, Any], sku: str) -> bool:
    for key in ("sku", "mpn", "gtin13", "gtin", "productID", "productGroupID"):
        value = product.get(key)
        if value not in (None, "") and str(value) == str(sku):
            return True
    return False


def _availability(value: Any) -> str | None:
    if value in (None, ""):
        return None
    text = str(value).strip()
    return text.rsplit("/", 1)[-1] if "/" in text else text


class JsonLdProductCollector(Collector):
    """Collect a product price from schema.org JSON-LD on a product page."""

    source = "ecommerce_jsonld"

    def collect(
        self,
        url: str,
        sku: str | None = None,
    ) -> dict[str, Any]:
        """Fetch ``url`` and parse its first Product/ProductGroup offer."""
        return self.parse_page(fetch_text(url), url, sku=sku)

    def parse_page(
        self,
        html: str,
        url: str,
        sku: str | None = None,
    ) -> dict[str, Any]:
        """Parse already-fetched HTML; useful for tests and batch jobs."""
        products = extract_jsonld_products(html)
        if sku:
            matching = [
                product
                for product in products
                if _product_matches_sku(product, sku)
            ]
            if matching:
                products = matching
            elif len(products) > 1:
                raise CollectorError(
                    f"JSON-LD Product with SKU {sku!r} was not found"
                )
        product, offer = _select_product_offer(
            products
        )
        resolved_sku, sku_source = _resolved_sku(product, url, sku)
        price = _offer_price(offer)
        if price is None:
            raise CollectorError("JSON-LD Product has no numeric price offer")

        obs = self._observation(
            f"ecommerce:{resolved_sku}",
            "price",
            price,
        )
        obs["extras"] = {
            "source": "jsonld",
            "product_url": url,
            "title": product.get("name"),
            "currency": offer.get("priceCurrency"),
            "availability": _availability(offer.get("availability")),
            "offer_url": offer.get("url"),
            "sku_source": sku_source,
        }
        return obs
