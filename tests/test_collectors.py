"""采集器测试。真实网络用例标记为 @pytest.mark.network，
默认跳过（用 `pytest -m network` 运行）。"""

from __future__ import annotations

import pytest

from collectors.base import CollectorError, create_collector
from collectors.ecommerce_collector import ECommerceDemoCollector
from tools.collector import collect_product_price


def test_factory_registers_all_sources():
    for src in (
        "github",
        "ecommerce_demo",
        "ecommerce_http",
        "ecommerce_feed",
        "ecommerce_jsonld",
        "appstore",
    ):
        assert create_collector(src) is not None


def test_factory_unknown_source():
    with pytest.raises(ValueError):
        create_collector("bogus")


def test_demo_price_deterministic_same_day():
    c = ECommerceDemoCollector()
    o1 = c.collect(sku="P1001")
    o2 = c.collect(sku="P1001")
    assert o1["value"] == o2["value"]
    assert o1["product_id"] == "ecommerce:P1001"
    assert o1["metric"] == "price"


def test_demo_price_stable_across_processes():
    """hash() is randomized per process (PYTHONHASHSEED) — the demo source
    must use a stable hash or scheduler runs see different prices."""
    import subprocess
    import sys

    code = (
        "from collectors.ecommerce_collector import ECommerceDemoCollector; "
        "print(ECommerceDemoCollector().collect(sku='P1001')['value'])"
    )
    values = {
        subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout.strip()
        for _ in range(3)
    }
    assert len(values) == 1, f"demo price varies across processes: {values}"


def test_demo_price_differs_by_sku():
    c = ECommerceDemoCollector()
    assert c.collect(sku="P1001")["value"] != c.collect(sku="P1002")["value"]


def test_demo_price_observation_shape():
    o = ECommerceDemoCollector().collect(sku="P1001")
    assert set(o) >= {"product_id", "metric", "value", "collected_at"}


def test_price_tool_requires_base_url_for_http():
    with pytest.raises(CollectorError, match="base_url"):
        collect_product_price("P1", source="http")


def test_price_tool_unknown_source():
    with pytest.raises(CollectorError, match="Unknown price source"):
        collect_product_price("P1", source="bogus")


def test_price_tool_stores_raw(tmp_db):
    obs = collect_product_price("P2001", source="demo")
    assert obs["product_id"] == "ecommerce:P2001"
    rows = tmp_db.query_raw("ecommerce:P2001", "price", 30)
    assert len(rows) == 1
    assert rows[0]["value"] == obs["value"]


def test_appstore_collector_returns_icon(monkeypatch):
    from collectors import appstore_collector as module

    monkeypatch.setattr(
        module.AppStoreCollector,
        "_get_json",
        lambda self, url: {
            "results": [{
                "averageUserRating": 4.5,
                "userRatingCount": 100,
                "trackName": "Demo App",
                "artworkUrl100": "https://example.com/icon.jpg",
            }]
        },
    )
    obs = module.AppStoreCollector().collect(app_id="123")

    assert obs["extras"]["icon_url"] == "https://example.com/icon.jpg"


@pytest.mark.network
def test_github_live():
    from collectors.github_collector import GitHubReleaseCollector

    obs = GitHubReleaseCollector().collect(owner="facebook", repo="react")
    assert obs["product_id"] == "github:facebook/react"
    assert obs["value"].startswith("v")
    assert "release_notes" in obs["extras"]


@pytest.mark.network
def test_github_tags_fallback_live():
    """Repos without GitHub Releases (tags only, e.g. django/django) must
    fall back to the newest tag instead of failing on /releases/latest 404."""
    from collectors.github_collector import GitHubReleaseCollector

    obs = GitHubReleaseCollector().collect(owner="django", repo="django")
    assert obs["product_id"] == "github:django/django"
    assert obs["value"]  # latest tag, e.g. stable/5.1.x
    assert "release_notes" in obs["extras"]


@pytest.mark.network
def test_appstore_live():
    from collectors.appstore_collector import AppStoreCollector

    obs = AppStoreCollector().collect(app_id="284882215")  # Facebook
    assert obs["metric"] == "rating"
    assert 0 <= obs["value"] <= 5
    assert obs["extras"]["app_name"] == "Facebook"
