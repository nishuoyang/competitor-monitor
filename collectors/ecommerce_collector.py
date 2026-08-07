"""E-commerce price collectors.

Two sources behind the same strategy interface:

- ``ecommerce_http``: fetches the current price of a product from a
  generic HTTP price endpoint (e.g. an internal catalog API or a
  scraping service). The endpoint contract is:
  ``GET {base_url}/products/{sku}/price``  ->  ``{"price": 123.45, "currency": "CNY"}``
- ``ecommerce_demo``: deterministic simulated prices (seeded random walk
  with occasional jumps). Useful for tests and for demoing the anomaly
  pipeline without a real store.

Metrics produced:
    - ``price``: current price (float) of a product.
"""

from __future__ import annotations

import hashlib
import random
from datetime import datetime
from typing import Any

import requests
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

import config
from collectors.base import Collector, CollectorError

_DEMO_DRIFT = 0.03  # max per-step price drift for the demo source
_DEMO_JUMP = 0.20   # chance of a big price jump per step


class ECommerceHttpCollector(Collector):
    """Fetches a product price from a generic HTTP price endpoint."""

    source = "ecommerce_http"

    def collect(self, base_url: str, sku: str, store: bool = True) -> dict[str, Any]:
        """Fetch the current price of a product.

        Args:
            base_url: endpoint base, e.g. "https://catalog.example.com/api".
            sku: product stock-keeping unit, e.g. "P1001".
            store: whether to persist the observation into raw_data.

        Returns:
            Observation dict with metric "price" (float).
        """
        product_id = f"ecommerce:{sku}"
        url = f"{base_url.rstrip('/')}/products/{sku}/price"
        try:
            data = self._get_json(url)
        except requests.RequestException as e:
            raise CollectorError(f"Price endpoint request failed for {product_id}: {e}") from e

        price = data.get("price")
        if price is None:
            raise CollectorError(f"Price endpoint for {product_id} returned no price field")
        return self._observation(product_id, "price", float(price))

    @retry(
        reraise=True,
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        retry=retry_if_exception_type((requests.RequestException,)),
    )
    def _get_json(self, url: str) -> dict[str, Any]:
        """GET with tenacity exponential backoff (3 attempts max)."""
        resp = requests.get(url, headers={"User-Agent": "competitor-monitor"}, timeout=15)
        resp.raise_for_status()
        return resp.json()


class ECommerceDemoCollector(Collector):
    """Deterministic simulated prices for demo/test purposes.

    The random walk is seeded by (sku, date) so that prices are stable
    within a day and reproducible across runs — suitable for baseline
    building and demoing the anomaly pipeline.
    """

    source = "ecommerce_demo"

    def collect(self, sku: str, base_price: float | None = None) -> dict[str, Any]:
        """Simulate today's price for a product.

        Args:
            sku: product stock-keeping unit, e.g. "P1001".
            base_price: starting price for the walk. If omitted, derived
                deterministically from the sku hash (100-500 range).

        Returns:
            Observation dict with metric "price" (float).
        """
        if base_price is None:
            base_price = 100.0 + (_stable_hash(sku) % 400)
        product_id = f"ecommerce:{sku}"

        # Deterministic per (sku, date) random walk.
        seed = _stable_hash(f"{sku}:{datetime.now().date().isoformat()}")
        rng = random.Random(seed)
        price = float(base_price)
        for _ in range(60):  # simulate ~60 days of drift
            price *= 1 + rng.uniform(-_DEMO_DRIFT, _DEMO_DRIFT)
            if rng.random() < _DEMO_JUMP:
                price *= 1 + rng.uniform(-0.3, 0.3)

        obs = self._observation(product_id, "price", round(price, 2))
        obs["extras"] = {"source": "demo", "base_price": base_price}
        return obs


def _stable_hash(text: str) -> int:
    """Deterministic hash across processes.

    Python's built-in hash() for str is randomized per process
    (PYTHONHASHSEED), which would make demo prices differ between
    scheduler runs. hashlib is stable.
    """
    return int.from_bytes(hashlib.md5(text.encode("utf-8")).digest()[:8], "big")

