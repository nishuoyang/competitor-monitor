"""Baseline tools tests: compare_metrics, detect_outliers, statistics."""

from __future__ import annotations

from tools.baseline import (
    compare_metrics,
    detect_outliers,
    get_baseline,
    get_statistics,
    predict_trend,
)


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
    tmp_db.insert_raw("p", "price", 100.0, "2026-08-01T09:00:00")
    tmp_db.insert_raw("p", "price", 102.0, "2026-08-02T09:00:00")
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
    for v in (100.0, 102.0, 98.0, 105.0, 101.0):
        tmp_db.insert_raw("p", "price", v, "2026-08-01T09:00:00")
    s = get_statistics("p", "price", 30)
    assert s["mean"] == 101.2
    assert s["min"] == 98.0
    assert s["max"] == 105.0


def test_detect_outliers_too_few_points(tmp_db):
    tmp_db.insert_raw("p", "m", 1.0, "2026-08-01T09:00:00")
    r = detect_outliers("p", "m", 30)
    assert r["fitted"] is False
    assert "10" in r["reason"]


def test_detect_outliers_spot_spike(tmp_db):
    # 15 stable points + 1 spike far away
    for i in range(15):
        tmp_db.insert_raw("p", "price", 100.0 + (i % 3), f"2026-07-{20+i:02d}T09:00:00")
    tmp_db.insert_raw("p", "price", 200.0, "2026-08-07T09:00:00")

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

    base = datetime(2026, 7, 20)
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

    base = datetime(2026, 7, 20)
    for i in range(15):
        tmp_db.insert_raw("p", "price", 50 + i * 3,
                          (base + timedelta(days=i)).isoformat(timespec="seconds"))
    r = predict_trend("p", "price", 30)
    assert r["direction"] == "up"
    assert r["predicted_value"] > r["last_value"]


def test_predict_trend_too_few_points(tmp_db):
    tmp_db.insert_raw("p", "m", 1.0, "2026-08-01T09:00:00")
    r = predict_trend("p", "m", 30)
    assert r["fitted"] is False
    assert "3" in r["reason"]
