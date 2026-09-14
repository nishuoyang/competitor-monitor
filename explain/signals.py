"""本地证据收集 —— 按 source 前缀分派，全部确定性、无 LLM。

证据是“可核查的原文”，不是结论。缺失时返回空列表，调用方据此跳过解释。
"""

from __future__ import annotations

import json
from typing import Any, TypedDict

import requests


class Evidence(TypedDict):
    kind: str  # release_notes | version_change | review
    product_id: str
    text: str
    url: str | None
    meta: dict[str, Any]


RELEASE_NOTES_MAX = 4000
REVIEWS_MAX = 20

_GITHUB_TOOLS = {"collect_latest_release", "compare_version_change"}
_REVIEWS_RSS = (
    "https://itunes.apple.com/{country}/rss/customerreviews/"
    "page=1/id={app_id}/sortby=mostrecent/json"
)


def collect_evidence(
    product_id: str, messages: list[dict[str, Any]]
) -> list[Evidence]:
    """Collect local evidence for one product from the run transcript.

    ecommerce_* sources deliberately return an empty list — there is no
    trustworthy local signal for a price move, so no explanation is produced.
    """
    if product_id.startswith("github:"):
        return _github_evidence(product_id, messages)
    if product_id.startswith("appstore:"):
        return _appstore_evidence(product_id, messages)
    return []


def _tool_results(
    messages: list[dict[str, Any]], names: set[str]
) -> list[dict[str, Any]]:
    """Pair tool calls with their results and parse the JSON payloads.

    Malformed payloads are skipped — the transcript is untrusted input.
    """
    pending: dict[str, str] = {}
    results: list[dict[str, Any]] = []
    for msg in messages:
        if msg.get("role") == "assistant":
            for call in msg.get("tool_calls") or []:
                fn = call.get("function") or {}
                if fn.get("name") in names:
                    pending[call.get("id")] = fn.get("name")
        elif msg.get("role") == "tool":
            if pending.pop(msg.get("tool_call_id"), None) is None:
                continue
            try:
                payload = json.loads(msg.get("content") or "{}")
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                results.append(payload)
    return results


def _github_evidence(
    product_id: str, messages: list[dict[str, Any]]
) -> list[Evidence]:
    evidence: list[Evidence] = []
    for payload in _tool_results(messages, _GITHUB_TOOLS):
        if payload.get("product_id") != product_id:
            continue
        extras = payload.get("extras") or {}
        notes = (extras.get("release_notes") or "").strip()
        if notes and notes != "(no release notes)":
            version = payload.get("value", "")
            evidence.append(
                {
                    "kind": "release_notes",
                    "product_id": product_id,
                    "text": f"版本 {version} 的 release notes:\n{notes}"[:RELEASE_NOTES_MAX],
                    "url": extras.get("html_url"),
                    "meta": {"version": version},
                }
            )
        change = payload.get("change")
        if change:
            evidence.append(
                {
                    "kind": "version_change",
                    "product_id": product_id,
                    "text": (
                        f"版本变化: {payload.get('previous')} -> "
                        f"{payload.get('current')} ({change})"
                    ),
                    "url": None,
                    "meta": {"change": change},
                }
            )
    return evidence


def _appstore_evidence(
    product_id: str, messages: list[dict[str, Any]]
) -> list[Evidence]:
    app_id = product_id.split(":", 1)[1]
    country = _appstore_country(app_id, messages)
    url = _REVIEWS_RSS.format(country=country, app_id=app_id)
    try:
        resp = requests.get(
            url, headers={"User-Agent": "competitor-monitor"}, timeout=15
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception:
        # Best-effort: the alert must not be delayed or blocked by this fetch.
        return []
    return parse_appstore_reviews(payload, product_id)


def _appstore_country(app_id: str, messages: list[dict[str, Any]]) -> str:
    """Reuse the storefront the collector was called with, default cn."""
    for payload in _tool_results(messages, {"collect_appstore_rating"}):
        if str(payload.get("product_id", "")).endswith(f":{app_id}"):
            country = (payload.get("extras") or {}).get("country")
            if country:
                return str(country)
    return "cn"


def parse_appstore_reviews(
    payload: dict[str, Any], product_id: str
) -> list[Evidence]:
    """Turn an iTunes customer-reviews payload into evidence items.

    The first entry is app metadata without ``im:rating``; it is skipped.
    """
    entries = ((payload or {}).get("feed") or {}).get("entry") or []
    if isinstance(entries, dict):
        entries = [entries]
    evidence: list[Evidence] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        rating = (entry.get("im:rating") or {}).get("label")
        if rating is None:
            continue
        title = (entry.get("title") or {}).get("label") or ""
        content = (entry.get("content") or {}).get("label") or ""
        author = ((entry.get("author") or {}).get("name") or {}).get("label") or ""
        updated = (entry.get("updated") or {}).get("label")
        try:
            rating_value: int | None = int(rating)
        except (TypeError, ValueError):
            rating_value = None
        evidence.append(
            {
                "kind": "review",
                "product_id": product_id,
                "text": f"[{rating} 星] {title}\n{content}".strip(),
                "url": None,
                "meta": {
                    "rating": rating_value,
                    "author": author,
                    "updated": updated,
                },
            }
        )
        if len(evidence) >= REVIEWS_MAX:
            break
    return evidence
