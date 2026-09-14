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
    # Relative timestamp: a hard-coded date falls outside the 30-day query
    # window as soon as the calendar moves on.
    ts = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")
    tmp_db.insert_raw("github:facebook/react", "latest_version", "v19.2.8", ts)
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


def test_upsert_and_get_alert_explanation(tmp_db):
    tmp_db.upsert_alert_explanation(
        alert_id=7,
        facts=[{"text": "近 20 条差评中 13 条提到登录失败", "evidence_index": 0}],
        inference="可能与 v19.2 的登录改动有关",
        sources=[{"title": "App Store 评论", "url": None}],
        search_query=None,
        search_used=False,
        model="fake",
    )
    row = tmp_db.get_alert_explanation(7)
    assert row["alert_id"] == 7
    assert row["facts"][0]["evidence_index"] == 0
    assert row["inference"] == "可能与 v19.2 的登录改动有关"
    assert row["sources"] == [{"title": "App Store 评论", "url": None}]
    assert row["search_used"] is False


def test_upsert_alert_explanation_overwrites(tmp_db):
    """同一告警重复解释（升级重发）应覆盖，不新增行。"""
    for inference in ("第一次", "第二次"):
        tmp_db.upsert_alert_explanation(
            alert_id=7, facts=[], inference=inference, sources=[],
            search_query=None, search_used=False, model="fake",
        )
    rows = tmp_db.execute("SELECT * FROM alert_explanations")
    assert len(rows) == 1
    assert tmp_db.get_alert_explanation(7)["inference"] == "第二次"


def test_get_alert_explanation_missing_returns_none(tmp_db):
    assert tmp_db.get_alert_explanation(999) is None


def test_notification_log_message_uses_config_limit(tmp_db):
    import config

    long_message = "x" * (config.NOTIFICATION_MESSAGE_MAX + 500)
    tmp_db.insert_notification_log(
        alert_id=None, product_id="p", channel="console",
        success=True, message=long_message,
    )
    row = tmp_db.execute("SELECT message FROM notification_logs")[0]
    assert len(row["message"]) == config.NOTIFICATION_MESSAGE_MAX


def test_eval_migration_adds_columns_to_existing_db(tmp_path):
    """老库（无新列）打开后应被自动补列，而不是报错。"""
    import sqlite3

    legacy = tmp_path / "legacy.db"
    conn = sqlite3.connect(legacy)
    conn.execute(
        "CREATE TABLE eval_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "task TEXT NOT NULL, success INTEGER NOT NULL, error TEXT, "
        "tool_calls INTEGER NOT NULL, latency_ms INTEGER NOT NULL, "
        "created_at TEXT NOT NULL)"
    )
    conn.commit()
    conn.close()

    from storage.database import Database

    db = Database(str(legacy))
    cols = {r["name"] for r in db.execute("PRAGMA table_info(eval_runs)")}
    assert {"product_id", "collection_ok", "error_summary"} <= cols
    db.insert_eval_run(
        "t", True, None, 0, 10, product_id="github:a/b",
        collection_ok=False, error_summary="SSL CERTIFICATE_VERIFY_FAILED",
    )
    row = db.execute("SELECT * FROM eval_runs")[0]
    assert row["product_id"] == "github:a/b"
    assert row["collection_ok"] == 0
    assert row["error_summary"] == "SSL CERTIFICATE_VERIFY_FAILED"
    db.close()


def test_recent_eval_runs_returns_newest_first(tmp_db):
    for i in range(3):
        tmp_db.insert_eval_run(
            f"task{i}", True, None, 0, 100 + i, product_id=f"p{i}",
            collection_ok=(i != 1),
            error_summary=None if i != 1 else "boom",
        )
    rows = tmp_db.recent_eval_runs(days=7, limit=2)
    assert [r["product_id"] for r in rows] == ["p2", "p1"]
    assert rows[0]["collection_ok"] is True
    assert rows[1]["collection_ok"] is False
    assert rows[1]["error_summary"] == "boom"


def test_eval_summary_reports_collection_rate(tmp_db):
    tmp_db.insert_eval_run("a", True, None, 0, 10, product_id="p1", collection_ok=True)
    tmp_db.insert_eval_run("b", True, None, 0, 10, product_id="p2", collection_ok=False)
    tmp_db.insert_eval_run("c", True, None, 0, 10, product_id=None, collection_ok=None)
    s = tmp_db.eval_summary(7)
    assert s["total_runs"] == 3
    assert s["collection_runs"] == 2
    assert s["collection_ok_runs"] == 1
    assert s["collection_rate"] == 0.5
