"""Collector tests. Real-network cases are marked @pytest.mark.network and
skipped by default (run with `pytest -m network`)."""

from __future__ import annotations

import pytest

from collectors.base import CollectorError, create_collector
from collectors.ecommerce_collector import ECommerceDemoCollector
from tools.collector import collect_product_price


def test_factory_registers_all_sources():
    for src in ("github", "ecommerce_demo", "ecommerce_http", "appstore"):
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


@pytest.mark.network
def test_github_live():
    from collectors.github_collector import GitHubReleaseCollector

    obs = GitHubReleaseCollector().collect(owner="facebook", repo="react")
    assert obs["product_id"] == "github:facebook/react"
    assert obs["value"].startswith("v")
    assert "release_notes" in obs["extras"]


@pytest.mark.network
def test_appstore_live():
    from collectors.appstore_collector import AppStoreCollector

    obs = AppStoreCollector().collect(app_id="284882215")  # Facebook
    assert obs["metric"] == "rating"
    assert 0 <= obs["value"] <= 5
    assert obs["extras"]["app_name"] == "Facebook"
