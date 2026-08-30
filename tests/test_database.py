"""数据库层测试：表结构、增删改查、去重、评估聚合。"""

from __future__ import annotations

from datetime import datetime, timedelta

from storage.database import Database


def test_schema_creates_tables(tmp_path):
    db = Database(str(tmp_path / "t.db"))
    tables = {r["name"] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}
    assert {"raw_data", "baselines", "alerts", "eval_runs"} <= tables


def test_raw_data_roundtrip(tmp_db):
    tmp_db.insert_raw("github:facebook/react", "latest_version", "v19.2.8", "2026-08-01T09:00:00")
    rows = tmp_db.query_raw("github:facebook/react", "latest_version", 30)
    assert len(rows) == 1
    assert rows[0]["value"] == "v19.2.8"


def test_raw_data_window_filter(tmp_db):
    now = datetime.now()
    tmp_db.insert_raw("p", "m", 1.0, (now - timedelta(days=5)).isoformat())
    tmp_db.insert_raw("p", "m", 2.0, (now - timedelta(days=40)).isoformat())
    rows = tmp_db.query_raw("p", "m", 30)
    assert len(rows) == 1
    assert rows[0]["value"] == 1.0  # 40-day-old point excluded


def test_baseline_upsert(tmp_db):
    tmp_db.update_baseline("p", "m", 100.0, 30)
    tmp_db.update_baseline("p", "m", 200.0, 30)
    b = tmp_db.get_baseline("p", "m", 30)
    assert b["value"] == 200.0  # upsert, not duplicate
    assert tmp_db.get_baseline("p", "m", 7) is None  # different window


def test_alert_dedup_window(tmp_db):
    a1 = tmp_db.insert_alert("p", "type_a", "warning", "d1")
    assert a1 > 0
    recent = tmp_db.find_recent_alert("p", "type_a", 24)
    assert recent is not None and recent["id"] == a1
    # same type within window -> found
    assert tmp_db.find_recent_alert("p", "type_a", 24)["id"] == a1
    # different type -> not found
    assert tmp_db.find_recent_alert("p", "type_b", 24) is None
    # old alert outside window -> not found
    tmp_db.execute(
        "UPDATE alerts SET created_at=? WHERE id=?",
        ((datetime.now() - timedelta(hours=48)).isoformat(), a1),
    )
    assert tmp_db.find_recent_alert("p", "type_a", 24) is None


def test_eval_aggregation(tmp_db):
    for _ in range(3):
        tmp_db.insert_eval_run("t1", True, None, 4, 1000)
    tmp_db.insert_eval_run("t2", False, "err", 3, 500)
    s = tmp_db.eval_summary(7)
    assert s["total_runs"] == 4
    assert s["success_runs"] == 3
    assert s["success_rate"] == 0.75
    assert s["avg_latency_ms"] == 1000
    assert s["max_latency_ms"] == 1000


def test_query_alerts_filters(tmp_db):
    tmp_db.insert_alert("ecommerce:P1", "price_drop", "critical", "跌 38%")
    tmp_db.insert_alert("ecommerce:P1", "price_drop", "info", "小跌")
    tmp_db.insert_alert("github:react", "version_upgrade", "info", "v20")
    all_rows = tmp_db.query_alerts(days=7)
    assert len(all_rows) == 3
    crit = tmp_db.query_alerts(days=7, severity="critical")
    assert len(crit) == 1 and crit[0]["severity"] == "critical"
    pid = tmp_db.query_alerts(days=7, product_id="github:react")
    assert len(pid) == 1 and pid[0]["product_id"] == "github:react"


def test_query_notifications_and_for_alert(tmp_db):
    alert_id = tmp_db.insert_alert("ecommerce:P1", "price_drop", "critical", "d")
    tmp_db.insert_notification_log(alert_id, "ecommerce:P1", "feishu", True, message="m1")
    rows = tmp_db.query_notifications(days=7)
    assert len(rows) == 1 and rows[0]["channel"] == "feishu"
    for_alert = tmp_db.query_notifications_for_alert(alert_id)
    assert len(for_alert) == 1 and for_alert[0]["success"] == 1


def test_query_alerts_attaches_notifications(tmp_db):
    alert_id = tmp_db.insert_alert("ecommerce:P1", "price_drop", "critical", "d")
    tmp_db.insert_notification_log(alert_id, "ecommerce:P1", "console", True, message="m")
    rows = tmp_db.query_alerts(days=7)
    assert "notifications" in rows[0]
    assert rows[0]["notifications"][0]["channel"] == "console"
