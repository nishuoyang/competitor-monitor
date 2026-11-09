"""通知工具测试：签名向量、未配置 URL 时跳过、未知通道。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import types
from urllib.parse import quote

import pytest

import config
from tools import notifier
from tools.notifier import _feishu_sign, send_webhook_alert


def test_feishu_sign_vector(monkeypatch):
    # Official convention: hmac(key=timestamp\nsecret, msg='')
    monkeypatch.setattr(config, "FLYBOOK_WEBHOOK_SECRET", "sec")
    notifier.config.FLYBOOK_WEBHOOK_SECRET = "sec"
    ts = "1756953031"
    expected = base64.b64encode(
        hmac.new(f"{ts}\nsec".encode(), digestmod=hashlib.sha256).digest()
    ).decode()
    assert _feishu_sign(ts) == expected


def test_dingtalk_sign_vector(monkeypatch):
    # DingTalk: hmac(key=secret, msg=timestamp_ms\nsecret)
    monkeypatch.setattr(config, "DINGTALK_WEBHOOK_SECRET", "sec")
    notifier.config.DINGTALK_WEBHOOK_SECRET = "sec"
    ts = "1756953031000"
    expected = base64.b64encode(
        hmac.new(b"sec", f"{ts}\nsec".encode(), hashlib.sha256).digest()
    ).decode()
    assert notifier._dingtalk_sign(ts) == expected


def test_webhook_skips_unconfigured(monkeypatch):
    monkeypatch.setattr(config, "FLYBOOK_WEBHOOK_URL", "")
    monkeypatch.setattr(config, "DINGTALK_WEBHOOK_URL", "")
    notifier.config.FLYBOOK_WEBHOOK_URL = ""
    notifier.config.DINGTALK_WEBHOOK_URL = ""
    r = send_webhook_alert("hi")
    assert r["channel"] == "all"
    assert all(item["sent"] is False and "skipped" in item for item in r["results"])


def test_webhook_unknown_channel():
    with pytest.raises(ValueError, match="Unknown webhook channel"):
        send_webhook_alert("hi", channel="slack")


def assert_sign_is_url_encoded(url: str, secret: str) -> None:
    """Reusable invariant: production URL must carry a URL-encoded sign.

    Shared with the mutation test so removing quote() in production code
    is guaranteed to turn a test red.
    """
    assert "sign=" in url, "请求未携带签名"
    sign = url.split("sign=")[1]
    # base64 的 + / = 在原始 query 里会被解码篡改（飞书 19021 的根因）
    assert "+" not in sign and "/" not in sign and "=" not in sign
    ts = url.split("timestamp=")[1].split("&")[0]
    raw = base64.b64encode(
        hmac.new(f"{ts}\n{secret}".encode(), digestmod=hashlib.sha256).digest()
    ).decode()
    assert sign == quote(raw, safe="")


def _capture_post(monkeypatch, captured):
    """Patch the HTTP layer only — production _signed_post_feishu still runs."""
    def fake_post(url, json=None, timeout=None):
        captured["url"] = url
        return types.SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"StatusCode": 0, "code": 0},
        )
    monkeypatch.setattr(notifier.requests, "post", fake_post)


def test_sign_is_url_encoded_in_url(monkeypatch):
    """不再 patch 被测的签名函数：真实走 _signed_post_feishu 并校验 URL。"""
    monkeypatch.setattr(config, "FLYBOOK_WEBHOOK_URL", "https://example.com/hook")
    monkeypatch.setattr(config, "FLYBOOK_WEBHOOK_SECRET", "sec")
    captured = {}
    _capture_post(monkeypatch, captured)
    assert notifier._send_feishu("hi")["sent"] is True
    assert_sign_is_url_encoded(captured["url"], "sec")


def test_signature_is_refreshed_on_every_attempt(monkeypatch):
    """tenacity 重试会再次调用签名函数；每次都必须是新的 timestamp + sign。"""
    monkeypatch.setattr(config, "FLYBOOK_WEBHOOK_SECRET", "sec")
    urls = []

    def fake_post(url, json=None, timeout=None):
        urls.append(url)
        return types.SimpleNamespace(
            raise_for_status=lambda: None, json=lambda: {"code": 0}
        )

    monkeypatch.setattr(notifier.requests, "post", fake_post)
    ticks = iter([1756953030, 1756953031, 1756953032])
    monkeypatch.setattr(notifier.time, "time", lambda: next(ticks))
    notifier._signed_post_feishu("https://example.com/hook", {"a": 1})
    notifier._signed_post_feishu("https://example.com/hook", {"a": 1})
    assert len(urls) == 2
    assert urls[0] != urls[1], "签名/时间戳不能在重试之间复用"
    for url in urls:
        assert_sign_is_url_encoded(url, "sec")


def test_console_alert(monkeypatch):
    captured = []
    monkeypatch.setattr("builtins.print", lambda *a: captured.append(" ".join(map(str, a))))
    r = notifier.send_console_alert("hello world")
    assert r["sent"] is True
    assert any("hello world" in line for line in captured)


def test_feishu_rich_uses_post_type(monkeypatch):
    import config as cfg

    monkeypatch.setattr(cfg, "FLYBOOK_WEBHOOK_URL", "https://example.com/hook")
    monkeypatch.setattr(cfg, "FLYBOOK_WEBHOOK_SECRET", "")
    notifier.config.FLYBOOK_WEBHOOK_URL = "https://example.com/hook"
    notifier.config.FLYBOOK_WEBHOOK_SECRET = ""

    captured = {}

    def fake_post(url, json=None, timeout=None):
        captured["payload"] = json
        return {"code": 0}

    monkeypatch.setattr(notifier, "_post", fake_post)
    notifier._send_feishu("第一行\n第二行", format="rich")
    payload = captured["payload"]
    assert payload["msg_type"] == "post"
    content = payload["content"]["post"]["zh-CN"]
    assert content["title"] == "竞品监控告警"
    # each line becomes a paragraph
    assert content["content"][0][0]["text"] == "第一行"
    assert content["content"][1][0]["text"] == "第二行"


def test_dingtalk_rich_uses_markdown(monkeypatch):
    import config as cfg

    monkeypatch.setattr(cfg, "DINGTALK_WEBHOOK_URL", "https://oapi.dingtalk.com/robot/send?access_token=x")
    monkeypatch.setattr(cfg, "DINGTALK_WEBHOOK_SECRET", "")
    notifier.config.DINGTALK_WEBHOOK_URL = "https://oapi.dingtalk.com/robot/send?access_token=x"
    notifier.config.DINGTALK_WEBHOOK_SECRET = ""

    captured = {}

    def fake_post(url, json=None, timeout=None):
        captured["payload"] = json
        return {"errcode": 0}

    monkeypatch.setattr(notifier, "_post", fake_post)
    notifier._send_dingtalk("**标题**\n内容", format="rich")
    payload = captured["payload"]
    assert payload["msgtype"] == "markdown"
    assert payload["markdown"]["title"] == "竞品监控告警"
    assert payload["markdown"]["text"] == "**标题**\n内容"
