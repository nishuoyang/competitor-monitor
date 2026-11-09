"""Shared HTTP helpers for product web collectors.

P2-4 outbound hardening: an LLM-influenced URL must never reach loopback,
private ranges or cloud metadata endpoints. We reject non-public hosts,
disable redirects (a public URL could otherwise bounce into the intranet)
and cap the response body. Every rejection is logged.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
from typing import Any
from urllib.parse import urlparse

import requests
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

import config
from collectors.base import CollectorError

logger = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MiB per outbound text response
_REDIRECT_CODES = {301, 302, 303, 307, 308}
_LOCAL_NAMES = {"localhost", "localhost.localdomain", "metadata",
                "metadata.google.internal"}
_EXTRA_BLOCKED_NETWORKS = (
    ipaddress.ip_network("169.254.0.0/16"),   # cloud metadata / link-local
    ipaddress.ip_network("100.64.0.0/10"),    # CGNAT
    ipaddress.ip_network("0.0.0.0/8"),
)


def _forbidden_ip(ip) -> bool:
    return bool(
        ip.is_private or ip.is_loopback or ip.is_link_local
        or ip.is_reserved or ip.is_multicast or ip.is_unspecified
        or any(ip in net for net in _EXTRA_BLOCKED_NETWORKS)
    )


def _blocked_reason(host: str, port: int | None) -> str | None:
    allowlist = {
        h.strip().lower() for h in config.OUTBOUND_HOST_ALLOWLIST.split(",")
        if h.strip()
    }
    lowered = host.lower()
    if allowlist and lowered not in allowlist:
        return f"host {host!r} is not in OUTBOUND_HOST_ALLOWLIST"
    if lowered in _LOCAL_NAMES:
        return f"host {host!r} is a loopback/metadata alias"

    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        ip = None
    if ip is not None and _forbidden_ip(ip):
        return f"host {host!r} is a private/loopback/link-local address"

    # DNS resolution is opt-in: offline tests must not require network, and
    # redirects are already disabled so DNS rebinding has no second hop.
    if ip is None and config.OUTBOUND_RESOLVE_DNS:
        try:
            infos = socket.getaddrinfo(host, port or 80)
        except socket.gaierror as exc:
            return f"DNS resolution failed for {host!r}: {exc}"
        for info in infos:
            resolved = ipaddress.ip_address(info[4][0])
            if _forbidden_ip(resolved):
                return f"host {host!r} resolves to private address {resolved}"
    return None


def validate_http_url(url: str) -> str:
    """Reject non-HTTP schemes, private/metadata hosts and embedded creds."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise CollectorError(f"URL must use http/https: {url!r}")
    if parsed.username or parsed.password:
        raise CollectorError("URL must not contain embedded credentials")
    host = parsed.hostname or ""
    try:
        port = parsed.port
    except ValueError as exc:
        raise CollectorError(f"URL has an invalid port: {url!r}") from exc
    reason = _blocked_reason(host, port)
    if reason:
        logger.warning("SSRF blocked outbound URL %r: %s", url, reason)
        raise CollectorError(f"出站 URL 被拒绝（SSRF 防护）：{reason}")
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
        allow_redirects=False,
    )
    if response.status_code in _REDIRECT_CODES:
        location = response.headers.get("Location", "")
        logger.warning("SSRF: redirect refused for %r -> %r", url, location)
        raise CollectorError(f"出站重定向被禁止（SSRF 防护）：{location}")
    response.raise_for_status()
    text = response.text
    if len(text.encode("utf-8", errors="replace")) > MAX_RESPONSE_BYTES:
        logger.warning("SSRF: oversized response from %r rejected", url)
        raise CollectorError(
            f"响应超过大小上限 {MAX_RESPONSE_BYTES} bytes，已拒绝"
        )
    return text


def fetch_text(url: str, timeout: int = 15) -> str:
    """Fetch a text resource with SSRF validation, redirect ban and size cap."""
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
        price = float(match.group(0).replace(",", ""))
    except ValueError:
        return None
    # P1-5: a remote "-99" must not become a fake critical price drop.
    if price < 0:
        return None
    return price


def currency_from_text(value: Any) -> str | None:
    """Extract a three-letter currency code from a price string."""
    if not isinstance(value, str):
        return None
    match = re.search(r"\b[A-Z]{3}\b", value.upper())
    return match.group(0) if match else None
