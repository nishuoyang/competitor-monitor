"""Shared HTTP helpers for product web collectors."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

import requests
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from collectors.base import CollectorError


def validate_http_url(url: str) -> str:
    """Reject non-HTTP URL schemes before making an outbound request."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise CollectorError(f"URL must use http/https: {url!r}")
    return url


@retry(
    reraise=True,
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    retry=retry_if_exception_type((requests.RequestException,)),
)
def _fetch_text(url: str, timeout: int = 15) -> str:
    response = requests.get(
        url,
        headers={"User-Agent": "competitor-monitor"},
        timeout=timeout,
    )
    response.raise_for_status()
    return response.text


def fetch_text(url: str, timeout: int = 15) -> str:
    """Fetch a text resource with HTTP validation and retry."""
    try:
        return _fetch_text(validate_http_url(url), timeout=timeout)
    except requests.RequestException as e:
        raise CollectorError(f"HTTP request failed for {url}: {e}") from e


def parse_price(value: Any) -> float | None:
    """Extract a numeric price from a number or formatted string."""
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return None
    match = re.search(r"[-+]?\d[\d,]*(?:\.\d+)?", value)
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return None


def currency_from_text(value: Any) -> str | None:
    """Extract a three-letter currency code from a price string."""
    if not isinstance(value, str):
        return None
    match = re.search(r"\b[A-Z]{3}\b", value.upper())
    return match.group(0) if match else None
