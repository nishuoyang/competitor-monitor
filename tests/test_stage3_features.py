"""阶段 3 特征测试：出站/Web 安全、测试与 CI、配置与文档工程。

对应 docs/optimization-plan.md 的 P2-4 / P2-5 / P2-6「可验证效果」。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


@pytest.fixture
def client(tmp_db):
    from fastapi.testclient import TestClient
    from webapp.app import create_app

    with TestClient(create_app(scheduler_enabled=False, timeout_minutes=5)) as c:
        yield c


# ---------------------------------------------------------------------------
# P2-4 · 出站与 Web 安全
# ---------------------------------------------------------------------------

PRIVATE_URLS = [
    "http://127.0.0.1/admin",
    "http://169.254.169.254/latest/meta-data/iam/security-credentials/",
    "http://10.0.0.5/internal",
    "http://192.168.1.1/feed.csv",
    "http://172.16.0.1/price",
    "http://[::1]/x",
    "http://localhost/private",
    "http://0.0.0.0/x",
]


@pytest.mark.parametrize("url", PRIVATE_URLS)
def test_private_and_metadata_urls_rejected(url, caplog):
    from collectors.base import CollectorError
    from collectors.web_utils import validate_http_url

    with caplog.at_level("WARNING"):
        with pytest.raises(CollectorError):
            validate_http_url(url)
    assert "SSRF" in caplog.text or "拒绝" in caplog.text or "blocked" in caplog.text.lower()


def test_public_url_still_allowed():
    from collectors.web_utils import validate_http_url

    assert validate_http_url("https://example.com/feed.csv") == "https://example.com/feed.csv"
    assert validate_http_url("https://shop.example.org/p/1") == "https://shop.example.org/p/1"


def test_redirect_is_rejected_before_following(monkeypatch):
    import types

    import requests
    from collectors import web_utils
    from collectors.base import CollectorError

    response = types.SimpleNamespace(
        status_code=302, headers={"Location": "http://127.0.0.1/secret"},
        text="", raise_for_status=lambda: None,
    )
    calls = []
    monkeypatch.setattr(
        web_utils.requests, "get",
        lambda url, **kwargs: (calls.append(kwargs), response)[1],
    )
    with pytest.raises(CollectorError, match="重定向|redirect"):
        web_utils.fetch_text("https://example.com/redirect")
    assert calls and calls[0].get("allow_redirects") is False


def test_oversized_response_is_rejected(monkeypatch):
    import types

    from collectors import web_utils
    from collectors.base import CollectorError

    response = types.SimpleNamespace(
        status_code=200, headers={}, text="x" * (web_utils.MAX_RESPONSE_BYTES + 1),
        raise_for_status=lambda: None,
    )
    monkeypatch.setattr(web_utils.requests, "get", lambda url, **kwargs: response)
    with pytest.raises(CollectorError, match="大小|size|上限"):
        web_utils.fetch_text("https://example.com/huge.csv")


def test_price_server_defaults_to_loopback():
    src = read("scripts/price_server.py")
    assert '"127.0.0.1"' in src
    assert '("0.0.0.0", args.port)' not in src
    assert "--host" in src
    assert "--bind-all" in src or "0.0.0.0" in src


def test_product_args_rejects_private_urls(client):
    r = client.post("/api/products", json={
        "product_id": "ecommerce:evil", "source": "ecommerce_feed",
        "metric": "price", "args": {"feed_url": "http://169.254.169.254/latest/meta-data"},
    })
    assert r.status_code == 400
    assert "URL" in r.text or "地址" in r.text or "参数" in r.text


def test_product_args_accepts_normal_public_url(client):
    r = client.post("/api/products", json={
        "product_id": "ecommerce:ok", "source": "ecommerce_feed",
        "metric": "price", "args": {"feed_url": "https://example.com/feed.csv", "sku": "P1"},
    })
    assert r.status_code == 200


def test_web_auth_csrf_and_rate_limit(tmp_db, monkeypatch):
    """默认关闭，开启后 401/403/429 都要生效。"""
    import config
    from fastapi.testclient import TestClient
    from webapp.app import create_app

    assert hasattr(config, "WEB_AUTH_ENABLED") and hasattr(config, "WEB_AUTH_TOKEN")
    monkeypatch.setattr(config, "WEB_AUTH_ENABLED", True)
    monkeypatch.setattr(config, "WEB_AUTH_TOKEN", "secret-token")
    monkeypatch.setattr(config, "WEB_RATE_LIMIT_PER_MINUTE", 3)
    monkeypatch.setattr(config, "WEB_CSRF_ENABLED", True)

    app = create_app(scheduler_enabled=False, timeout_minutes=5)
    with TestClient(app) as c:
        assert c.get("/api/overview").status_code == 401
        ok = c.get("/api/overview", headers={"X-Web-Token": "secret-token"})
        assert ok.status_code == 200
        # 写操作缺 CSRF 头 → 403
        denied = c.post(
            "/api/hitl/pending/decision",
            headers={"X-Web-Token": "secret-token"},
            json={"decision": "approve"},
        )
        assert denied.status_code == 403
        # 超过每分钟限额 → 429
        codes = [
            c.get("/api/overview", headers={"X-Web-Token": "secret-token"}).status_code
            for _ in range(6)
        ]
        assert 429 in codes


def test_security_module_exists_with_three_controls():
    src = read("webapp/security.py")
    for token in ("X-Web-Token", "CSRF", "429"):
        assert token in src


# ---------------------------------------------------------------------------
# P2-5 · 测试与 CI
# ---------------------------------------------------------------------------

def test_notifier_test_no_longer_patches_signed_post():
    src = read("tests/test_notifier.py")
    assert 'setattr(notifier, "_signed_post_feishu"' not in src
    assert "requests.post" in src or "notifier.requests" in src
    assert "assert_sign_is_url_encoded" in src


def test_mutation_quote_removal_is_detected(monkeypatch):
    """删掉生产代码里的 quote，签名断言必须变红。"""
    import types
    from urllib.parse import quote

    import config as cfg
    from tools import notifier

    monkeypatch.setattr(cfg, "FLYBOOK_WEBHOOK_URL", "https://example.com/hook")
    monkeypatch.setattr(cfg, "FLYBOOK_WEBHOOK_SECRET", "sec")
    monkeypatch.setattr(notifier, "quote", lambda s, safe="": s)  # 模拟变异

    captured = {}

    def fake_post(url, json=None, timeout=None):
        captured["url"] = url
        return types.SimpleNamespace(raise_for_status=lambda: None,
                                    json=lambda: {"StatusCode": 0, "code": 0})

    monkeypatch.setattr(notifier.requests, "post", fake_post)
    notifier._send_feishu("hi")
    from test_notifier import assert_sign_is_url_encoded

    with pytest.raises(AssertionError):
        assert_sign_is_url_encoded(captured["url"], "sec")
    # 生产代码未变异时同一个 helper 必须通过
    monkeypatch.setattr(notifier, "quote", quote)
    notifier._send_feishu("hi")
    assert_sign_is_url_encoded(captured["url"], "sec")


def test_github_collector_has_offline_suite():
    p = ROOT / "tests/test_github_collector_offline.py"
    assert p.exists()
    src = p.read_text(encoding="utf-8")
    assert len(re.findall(r"^def test_", src, re.M)) >= 4


def test_pytest_ini_strict_markers():
    assert "--strict-markers" in read("pytest.ini")


def test_ci_has_coverage_gate_lint_and_timeout():
    src = read(".github/workflows/ci.yml")
    assert "--cov-fail-under" in src
    assert "--cov=" in src
    assert "ruff" in src
    assert "--timeout" in src or "timeout" in src.lower()


def test_requirements_still_locked_with_pytest():
    lines = [l.strip() for l in read("requirements.txt").splitlines()
             if l.strip() and not l.strip().startswith("#")]
    assert all("==" in l for l in lines)
    assert any(l.lower().startswith("pytest==") for l in lines)


# ---------------------------------------------------------------------------
# P2-6 · 配置与文档工程
# ---------------------------------------------------------------------------

def test_bad_int_config_reports_field_name():
    env = dict(os.environ, SCHEDULE_HOUR="abc")
    proc = subprocess.run(
        [sys.executable, "-c", "import config"],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode != 0
    out = proc.stderr + proc.stdout
    assert "SCHEDULE_HOUR" in out
    assert "整数" in out or "integer" in out.lower()


def test_valid_config_still_loads():
    env = dict(os.environ, SCHEDULE_HOUR="7", SCHEDULE_MINUTE="15")
    proc = subprocess.run(
        [sys.executable, "-c", "import config; print(config.SCHEDULE_HOUR, config.SCHEDULE_MINUTE)"],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "7 15"


def test_dead_config_removed():
    assert "SCHEDULE_RUN_ON_START" not in read("config.py")
    assert "SCHEDULE_RUN_ON_START" not in read(".env.example")


def test_three_adrs_exist():
    adrs = sorted((ROOT / "docs/adr").glob("*.md"))
    assert len(adrs) >= 3
    text = " ".join(p.read_text(encoding="utf-8") for p in adrs)
    assert "不做数学" in text or "arithmetic" in text.lower()
    assert "SQLite" in text
    assert "通知工具" in text or "HITL" in text


def test_mermaid_architecture_diagram_present():
    readme = read("README.md")
    assert "```mermaid" in readme
    assert "fetch_analyze" in readme
    assert "notify" in readme


def test_no_personal_absolute_paths_in_docs():
    offenders = []
    for p in (ROOT / "docs").rglob("*.md"):
        if p.name == "optimization-plan.md":
            continue
        text = p.read_text(encoding="utf-8")
        for pattern in (r"C:\\Users\\ASUS", r"E:\\AiProject", r"E:/AiProject"):
            if re.search(pattern, text):
                offenders.append(str(p.relative_to(ROOT)))
    assert not offenders, f"文档仍含个人绝对路径: {offenders}"


def test_readme_relative_links_resolve():
    readme = read("README.md")
    links = re.findall(r"\[[^\]]+\]\(([^)]+)\)", readme)
    bad = []
    for href in links:
        if href.startswith(("http://", "https://", "#", "mailto:")):
            continue
        target = ROOT / href.split("#")[0]
        if not target.exists():
            bad.append(href)
    assert not bad, f"README 存在失效相对链接: {bad}"
