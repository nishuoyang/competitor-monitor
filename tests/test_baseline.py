"""基线工具测试：compare_metrics、detect_outliers、统计函数。"""

from __future__ import annotations

from datetime import datetime, timedelta

from tools.baseline import (
    compare_metrics,
    compare_version_change,
    compare_versions,
    detect_outliers,
    get_baseline,
    get_statistics,
    predict_trend,
)


def _days_ago(days: int) -> str:
    """A timestamp `days` before now.

    Window-based tests must not use hard-coded dates: these tests originally
    used fixed 2026-08-xx literals, which silently fell outside the 30-day
    query window once the calendar moved on.
    """
    return (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")


class TestCompareMetrics:
    def test_equal_no_anomaly(self):
        r = compare_metrics(100, 100)
        assert r["is_anomaly"] is False
        assert r["direction"] == "none"

    def test_within_threshold(self):
        r = compare_metrics(108, 100)
        assert r["is_anomaly"] is False  # 8% < 10%

    def test_over_threshold_up(self):
        r = compare_metrics(130, 100)
        assert r["is_anomaly"] is True
        assert r["direction"] == "up"
        assert r["deviation_ratio"] == 0.3

    def test_over_threshold_down(self):
        r = compare_metrics(80, 100)
        assert r["is_anomaly"] is True
        assert r["direction"] == "down"

    def test_custom_threshold(self):
        assert compare_metrics(105, 100, threshold=0.02)["is_anomaly"] is True
        assert compare_metrics(105, 100, threshold=0.1)["is_anomaly"] is False

    def test_allow_upward(self):
        assert compare_metrics(130, 100, allow_upward=True)["is_anomaly"] is False
        # downward still flagged
        assert compare_metrics(80, 100, allow_upward=True)["is_anomaly"] is True

    def test_zero_baseline(self):
        r = compare_metrics(0, 0)
        assert r["is_anomaly"] is False
        r2 = compare_metrics(5, 0)
        assert r2["is_anomaly"] is True


def test_get_baseline_mean(tmp_db):
    tmp_db.insert_raw("p", "price", 100.0, _days_ago(2))
    tmp_db.insert_raw("p", "price", 102.0, _days_ago(1))
    b = get_baseline("p", "price", 30)
    assert b["baseline_value"] == 101.0
    assert b["data_points"] == 2
    # cached into baselines table
    assert tmp_db.get_baseline("p", "price", 30)["value"] == 101.0


def test_get_baseline_no_data(tmp_db):
    b = get_baseline("nope", "m", 7)
    assert b["baseline_value"] is None
    assert b["data_points"] == 0


def test_get_statistics(tmp_db):
    ts = _days_ago(2)
    for v in (100.0, 102.0, 98.0, 105.0, 101.0):
        tmp_db.insert_raw("p", "price", v, ts)
    s = get_statistics("p", "price", 30)
    assert s["mean"] == 101.2
    assert s["min"] == 98.0
    assert s["max"] == 105.0


def test_detect_outliers_too_few_points(tmp_db):
    tmp_db.insert_raw("p", "m", 1.0, _days_ago(1))
    r = detect_outliers("p", "m", 30)
    assert r["fitted"] is False
    assert "10" in r["reason"]


def test_detect_outliers_spot_spike(tmp_db):
    from datetime import datetime, timedelta

    # 15 stable points + 1 spike far away, all within the 30-day window
    base = datetime.now() - timedelta(days=20)
    for i in range(15):
        ts = (base + timedelta(days=i)).isoformat(timespec="seconds")
        tmp_db.insert_raw("p", "price", 100.0 + (i % 3), ts)
    spike = (datetime.now() - timedelta(days=2)).isoformat(timespec="seconds")
    tmp_db.insert_raw("p", "price", 200.0, spike)

    r = detect_outliers("p", "price", 30)
    assert r["fitted"] is True
    assert 200.0 in r["history_outliers"]
    assert r["current_is_outlier"] is None  # no current passed

    r2 = detect_outliers("p", "price", 30, current=101.0)
    assert r2["current_is_outlier"] is False
    r3 = detect_outliers("p", "price", 30, current=200.0)
    assert r3["current_is_outlier"] is True


def test_predict_trend_down(tmp_db):
    from datetime import datetime, timedelta

    base = datetime.now() - timedelta(days=15)
    for i in range(15):
        tmp_db.insert_raw("p", "price", 100 - i * 2.5,
                          (base + timedelta(days=i)).isoformat(timespec="seconds"))
    r = predict_trend("p", "price", 30, horizon=7)
    assert r["fitted"] is True
    assert r["direction"] == "down"
    assert r["slope_per_day"] == -2.5
    assert r["predicted_value"] == 47.5
    assert r["predicted_change_ratio"] < 0  # negative change


def test_predict_trend_up(tmp_db):
    from datetime import datetime, timedelta

    # 相对基准，与 test_predict_trend_down 一致：写死的 2026-07-20 会随时间
    # 滑出 30 天窗口，导致没有数据点、direction 变成 None。
    base = datetime.now() - timedelta(days=15)
    for i in range(15):
        tmp_db.insert_raw("p", "price", 50 + i * 3,
                          (base + timedelta(days=i)).isoformat(timespec="seconds"))
    r = predict_trend("p", "price", 30)
    assert r["direction"] == "up"
    assert r["predicted_value"] > r["last_value"]


def test_predict_trend_too_few_points(tmp_db):
    tmp_db.insert_raw("p", "m", 1.0, _days_ago(1))
    r = predict_trend("p", "m", 30)
    assert r["fitted"] is False
    assert "3" in r["reason"]


class TestCompareVersions:
    def test_upgrade_downgrade_same(self):
        assert compare_versions("v16.3.2", "v16.3.0")["change"] == "upgrade"
        assert compare_versions("v16.3.0", "v16.3.2")["change"] == "downgrade"
        assert compare_versions("v16.3.2", "v16.3.2")["change"] == "same"

    def test_patch_minor_major(self):
        assert compare_versions("v2.0.0", "v1.9.9")["change"] == "upgrade"
        assert compare_versions("v1.10.0", "v1.9.9")["change"] == "upgrade"
        assert compare_versions("v1.9.10", "v1.9.9")["change"] == "upgrade"

    def test_messy_tag_formats(self):
        assert compare_versions("langchain-core==1.6.0", "1.5.3")["change"] == "upgrade"
        assert compare_versions("stable/5.1.x", "stable/5.0.x")["change"] == "upgrade"
        assert compare_versions("dsh-v0.1.1-rc.2", "0.1.0")["change"] == "upgrade"

    def test_prerelease_below_release(self):
        assert compare_versions("v1.0.0", "v1.0.0-rc.1")["change"] == "upgrade"
        assert compare_versions("v1.0.0-rc.2", "v1.0.0-rc.1")["change"] == "upgrade"
        assert compare_versions("v1.0.0-rc.1", "v1.0.0-beta.1")["change"] == "upgrade"

    def test_unparseable(self):
        assert compare_versions("nightly", "stable")["change"] == "unknown"
        assert compare_versions("nightly", "nightly")["change"] == "same"


class TestCompareVersionChange:
    def test_upgrade_detected(self, tmp_db):
        # current value already stored by collect_latest_release (store=True)
        tmp_db.insert_raw("github:vercel/next.js", "latest_version", "v16.3.0", _days_ago(10))
        tmp_db.insert_raw("github:vercel/next.js", "latest_version", "v16.3.2", _days_ago(1))
        r = compare_version_change("github:vercel/next.js", "latest_version", 30, "v16.3.2")
        assert r["change"] == "upgrade"
        assert r["previous"] == "v16.3.0"

    def test_repeat_same_version_not_flagged(self, tmp_db):
        tmp_db.insert_raw("github:vercel/next.js", "latest_version", "v16.3.0", _days_ago(10))
        tmp_db.insert_raw("github:vercel/next.js", "latest_version", "v16.3.2", _days_ago(2))
        tmp_db.insert_raw("github:vercel/next.js", "latest_version", "v16.3.2", _days_ago(1))
        r = compare_version_change("github:vercel/next.js", "latest_version", 30, "v16.3.2")
        assert r["change"] == "same"

    def test_rollback_detected(self, tmp_db):
        tmp_db.insert_raw("github:facebook/react", "latest_version", "v19.0.0", _days_ago(10))
        tmp_db.insert_raw("github:facebook/react", "latest_version", "v18.3.1", _days_ago(1))
        r = compare_version_change("github:facebook/react", "latest_version", 30, "v18.3.1")
        assert r["change"] == "downgrade"

    def test_first_observation(self, tmp_db):
        tmp_db.insert_raw("github:foo/bar", "latest_version", "v1.0.0", _days_ago(1))
        r = compare_version_change("github:foo/bar", "latest_version", 30, "v1.0.0")
        assert r["change"] == "first"
        assert r["previous"] is None

    def test_no_data(self, tmp_db):
        r = compare_version_change("github:nope/nope", "latest_version", 30, "v1.0.0")
        assert r["change"] == "first"
