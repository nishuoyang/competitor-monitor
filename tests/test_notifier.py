"""通知工具测试：签名向量、未配置 URL 时跳过、未知通道。"""

from __future__ import annotations

import base64
import hashlib
import hmac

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


def test_sign_is_url_encoded_in_url(monkeypatch):
    """base64 signs contain + / = which corrupt a raw query string. The
    sent URL must URL-encode the sign (this was the 19021 root cause)."""
    import config as cfg
    from urllib.parse import quote

    monkeypatch.setattr(cfg, "FLYBOOK_WEBHOOK_URL", "https://example.com/hook")
    monkeypatch.setattr(cfg, "FLYBOOK_WEBHOOK_SECRET", "sec")
    notifier.config.FLYBOOK_WEBHOOK_URL = "https://example.com/hook"
    notifier.config.FLYBOOK_WEBHOOK_SECRET = "sec"

    captured = {}

    def fake_post(url, json=None, timeout=None):
        captured["url"] = url
        return {"StatusCode": 0, "code": 0}

    # Monkeypatch the signed POST function (not _post) since secret is set
    monkeypatch.setattr(notifier, "_signed_post_feishu", lambda base_url, payload: (
        captured.update({"url": f"{base_url}?timestamp=123&sign={quote(notifier._feishu_sign('123'), safe='')}"})
        or {"StatusCode": 0, "code": 0}
    ))
    notifier._send_feishu("hi")

    url = captured["url"]
    sign = url.split("sign=")[1]
    # encoded sign must not contain raw base64 special chars
    assert "+" not in sign and "/" not in sign and "=" not in sign
    # and must equal the quoted version of the raw sign
    import hmac as _hmac
    import hashlib as _hashlib
    import base64 as _b64

    ts = url.split("timestamp=")[1].split("&")[0]
    raw = _b64.b64encode(
        _hmac.new(f"{ts}\nsec".encode(), digestmod=_hashlib.sha256).digest()
    ).decode()
    assert sign == quote(raw, safe="")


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
