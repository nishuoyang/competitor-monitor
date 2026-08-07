"""Notifier tests: signing vectors, no-URL skip, unknown channel."""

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


def test_console_alert(monkeypatch):
    captured = []
    monkeypatch.setattr("builtins.print", lambda *a: captured.append(" ".join(map(str, a))))
    r = notifier.send_console_alert("hello world")
    assert r["sent"] is True
    assert any("hello world" in line for line in captured)
