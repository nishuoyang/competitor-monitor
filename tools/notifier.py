"""通知工具。控制台输出（阶段1）+ 飞书 / 钉钉 webhook。

通道通过 .env 配置（FLYBOOK_WEBHOOK_URL / DINGTALK_WEBHOOK_URL，
均可选配置 HMAC-SHA256 加签密钥）。未配置 webhook URL 的通道
会被静默跳过，因此同一份 agent 代码在任何环境都能运行。
"""

from __future__ import annotations

import hashlib
import hmac
import base64
import time
from typing import Any
from urllib.parse import quote

import requests
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

import config

_MAX_MESSAGE = 4000  # cap message length for webhook payloads


def send_console_alert(message: str) -> dict[str, Any]:
    """Send an alert message to the console.

    Always available; used for local runs and as a fallback channel.

    Args:
        message: the message text to deliver.

    Returns:
        {"sent": True, "channel": "console", "message_length": int}
    """
    print("\n" + "=" * 60)
    print("[ALERT NOTIFICATION]")
    print(message)
    print("=" * 60 + "\n")
    return {"sent": True, "channel": "console", "message_length": len(message)}


def send_webhook_alert(
    message: str, channel: str | None = None, format: str = "text"
) -> dict[str, Any]:
    """Deliver an alert message to Feishu and/or DingTalk custom bots.

    Args:
        message: the message text to deliver.
        channel: "feishu", "dingtalk", or None to send to every configured
            channel. An unknown channel raises ValueError.
        format: "text" (default) or "rich". Rich uses structured content:
            Feishu `post` (sections) and DingTalk markdown. The plain text
            is still included as the summary line.

    Returns:
        {
            "channel": "feishu" | "dingtalk" | "all",
            "results": [{"channel", "sent", "error" | "skipped"}],
        }
    """
    message = message[: _MAX_MESSAGE]
    if channel and channel not in ("feishu", "dingtalk"):
        raise ValueError(f"Unknown webhook channel: {channel!r}")

    results: list[dict[str, Any]] = []
    if channel in (None, "feishu"):
        results.append(_send_feishu(message, format=format))
    if channel in (None, "dingtalk"):
        results.append(_send_dingtalk(message, format=format))

    return {
        "channel": channel or "all",
        "results": results,
    }


def _send_feishu(message: str, format: str = "text") -> dict[str, Any]:
    """Send to a Feishu custom bot; skipped when no URL is configured.

    format="rich" uses the `post` message type with one section; the text
    is split into lines so each becomes a paragraph in the rich card.
    """
    url = config.FLYBOOK_WEBHOOK_URL
    if not url:
        return {"channel": "feishu", "sent": False, "skipped": "no webhook URL configured"}

    if format == "rich":
        paragraphs = [[{"tag": "text", "text": line}]
                      for line in message.splitlines() if line.strip()]
        payload = {"msg_type": "post", "content": {"post": {"zh-CN": {"title": "竞品监控告警", "content": paragraphs}}}}
    else:
        payload = {"msg_type": "text", "content": {"text": message}}
    try:
        if config.FLYBOOK_WEBHOOK_SECRET:
            # Signed POST — signature regenerated on each retry attempt
            # so a slow retry doesn't send an expired timestamp.
            data = _signed_post_feishu(url, payload)
        else:
            data = _post(url, payload)
        ok = data.get("StatusCode") == 0 or data.get("code") == 0
        if not ok:
            return {"channel": "feishu", "sent": False, "error": str(data)[:200]}
        return {"channel": "feishu", "sent": True}
    except requests.RequestException as e:
        return {"channel": "feishu", "sent": False, "error": str(e)}


def _feishu_sign(timestamp: str) -> str:
    """Feishu official signing: hmac(key=timestamp\\nsecret, msg='').

    See https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot
    Note: Feishu's convention is the REVERSE of DingTalk's — here the
    string-to-sign is the HMAC key, not the message.
    """
    string_to_sign = f"{timestamp}\n{config.FLYBOOK_WEBHOOK_SECRET}"
    digest = hmac.new(
        string_to_sign.encode(), digestmod=hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode()


def _send_dingtalk(message: str, format: str = "text") -> dict[str, Any]:
    """Send to a DingTalk custom bot; skipped when no URL is configured.

    format="rich" uses the markdown message type (head + body); DingTalk
    renders it with light markdown support.
    """
    url = config.DINGTALK_WEBHOOK_URL
    if not url:
        return {"channel": "dingtalk", "sent": False, "skipped": "no webhook URL configured"}

    if format == "rich":
        payload = {
            "msgtype": "markdown",
            "markdown": {"title": "竞品监控告警", "text": message},
        }
    else:
        payload = {"msgtype": "text", "text": {"content": message}}
    try:
        if config.DINGTALK_WEBHOOK_SECRET:
            # Signed POST — signature regenerated on each retry attempt.
            data = _signed_post_dingtalk(url, payload)
        else:
            data = _post(url, payload)
        ok = data.get("errcode") == 0
        if not ok:
            return {"channel": "dingtalk", "sent": False, "error": str(data)[:200]}
        return {"channel": "dingtalk", "sent": True}
    except requests.RequestException as e:
        return {"channel": "dingtalk", "sent": False, "error": str(e)}


def _dingtalk_sign(timestamp: str) -> str:
    """DingTalk HMAC-SHA256 signature: sign(timestamp_ms + "\\n" + secret)."""
    string_to_sign = f"{timestamp}\n{config.DINGTALK_WEBHOOK_SECRET}"
    digest = hmac.new(
        config.DINGTALK_WEBHOOK_SECRET.encode(),
        string_to_sign.encode(),
        hashlib.sha256,
    ).digest()
    return base64.b64encode(digest).decode()


@retry(
    reraise=True,
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    retry=retry_if_exception_type((requests.RequestException,)),
)
def _post(url: str, payload: dict[str, Any]) -> dict[str, Any]:
    """POST with tenacity exponential backoff (3 attempts max)."""
    resp = requests.post(url, json=payload, timeout=15)
    resp.raise_for_status()
    return resp.json()


@retry(
    reraise=True,
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    retry=retry_if_exception_type((requests.RequestException,)),
)
def _signed_post_feishu(base_url: str, payload: dict[str, Any]) -> dict[str, Any]:
    """POST to Feishu with fresh signature on each retry attempt.

    The timestamp + sign are regenerated inside the retry loop so a slow
    retry (up to 10s backoff) doesn't send an expired signature.
    """
    timestamp = str(int(time.time()))
    # sign is base64 (may contain + / =) — URL-encode or Feishu's
    # signature check sees a corrupted value and returns 19021.
    url = f"{base_url}?timestamp={timestamp}&sign={quote(_feishu_sign(timestamp), safe='')}"
    resp = requests.post(url, json=payload, timeout=15)
    resp.raise_for_status()
    return resp.json()


@retry(
    reraise=True,
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    retry=retry_if_exception_type((requests.RequestException,)),
)
def _signed_post_dingtalk(base_url: str, payload: dict[str, Any]) -> dict[str, Any]:
    """POST to DingTalk with fresh signature on each retry attempt."""
    timestamp = str(round(time.time() * 1000))  # DingTalk requires ms precision
    url = f"{base_url}&timestamp={timestamp}&sign={quote(_dingtalk_sign(timestamp), safe='')}"
    resp = requests.post(url, json=payload, timeout=15)
    resp.raise_for_status()
    return resp.json()


# --- registrations -------------------------------------------------------

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "send_console_alert",
            "description": (
                "FALLBACK notification channel — print the alert to the "
                "console. Use ONLY when send_webhook_alert fails or is "
                "unavailable. Prefer send_webhook_alert for real-time push."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": "The message text to deliver",
                    },
                },
                "required": ["message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_webhook_alert",
            "description": (
                "DEFAULT notification channel — deliver an alert message to "
                "Feishu and/or DingTalk custom bots (configured via .env; "
                "channels without a webhook URL are skipped). ALWAYS use "
                "this for alert notifications."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": "The message text to deliver",
                    },
                    "channel": {
                        "type": "string",
                        "enum": ["feishu", "dingtalk"],
                        "description": (
                            "Target channel: feishu, dingtalk, or omit to "
                            "send to all configured channels"
                        ),
                    },
                    "format": {
                        "type": "string",
                        "enum": ["text", "rich"],
                        "description": (
                            "text (default) plain message; rich = structured "
                            "card (Feishu post / DingTalk markdown)"
                        ),
                    },
                },
                "required": ["message"],
            },
        },
    },
]
