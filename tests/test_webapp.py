"""Web 管理台页面与 API 测试（TestClient，零网络）。"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from webapp.app import create_app


@pytest.fixture
def client(tmp_db):
    app = create_app(scheduler_enabled=False, timeout_minutes=5)
    with TestClient(app) as c:
        yield c


def test_pages_render(client):
    for path in ["/", "/products", "/alerts", "/notifications"]:
        r = client.get(path)
        assert r.status_code == 200
        assert "竞品监控" in r.text


def test_pages_include_key_elements(client):
    assert "btn-check-all" in client.get("/").text
    assert "btn-save-schedule" in client.get("/").text
    assert "schedule-interval-minutes" in client.get("/").text
    assert "products-tbody" in client.get("/products").text
    assert "alerts-tbody" in client.get("/alerts").text
    assert "notifications-tbody" in client.get("/notifications").text
    assert "echarts.min.js" in client.get("/").text


def test_schedule_api_defaults_and_daily_update(client, tmp_db):
    d = client.get("/api/schedule").json()
    assert d["interval_minutes"] >= 0
    assert d["start_at"]
    assert d["description"]

    r = client.post("/api/schedule", json={
        "interval_minutes": 0,
        "start_now": False,
        "start_at": "08:15",
    })
    assert r.status_code == 200
    body = r.json()
    assert body["interval_minutes"] == 0
    assert body["start_at"] == "08:15"
    assert body["description"] == "daily at 08:15"

    row = tmp_db.get_scheduler_settings()
    assert row["interval_minutes"] == 0
    assert row["start_at"] == "08:15"


def test_schedule_api_interval_save(client, tmp_db):
    r = client.post("/api/schedule", json={
        "interval_minutes": 15,
        "start_now": False,
        "start_at": "09:30",
    })
    assert r.status_code == 200
    body = r.json()
    assert body["interval_minutes"] == 15
    assert body["start_at"] == "09:30"
    assert "every 15m" in body["description"]


def test_schedule_api_start_now_save(client, tmp_db):
    r = client.post("/api/schedule", json={
        "interval_minutes": 10,
        "start_now": True,
        "start_at": None,
    })
    assert r.status_code == 200
    body = r.json()
    assert body["start_now"] is True
    assert "scheduler start minute" in body["description"]


def test_schedule_api_rejects_invalid_time(client):
    r = client.post("/api/schedule", json={
        "interval_minutes": 10,
        "start_now": False,
        "start_at": "25:00",
    })
    assert r.status_code == 400


def test_overview_shape(client, tmp_db):
    tmp_db.insert_alert("ecommerce:P1", "price_drop", "critical", "跌 38%")
    d = client.get("/api/overview").json()
    assert d["active_products"] == 0
    assert d["today_alerts"] == 1
    assert d["pending_count"] == 0
    assert d["running"] == 0
    assert set(d["notification_7d"]) == {"success_rate", "total", "sent"}
    assert len(d["recent_alerts"]) == 1


def test_products_crud(client, tmp_db):
    r = client.post("/api/products", json={
        "product_id": "ecommerce:P1", "source": "ecommerce_demo", "metric": "price",
    })
    assert r.status_code == 200
    body = r.json()
    assert body["registered"] is True

    d = client.get("/api/products").json()
    assert d["count"] == 1
    assert d["products"][0]["active"] == 1

    r = client.post("/api/products/pause", params={"product_id": "ecommerce:P1"})
    assert r.json()["deactivated"] is True

    r = client.post("/api/products/resume", params={"product_id": "ecommerce:P1"})
    assert r.json()["active"] is True
    d = client.get("/api/products").json()
    assert d["products"][0]["active"] == 1


def test_register_invalid_source_400(client):
    r = client.post("/api/products", json={
        "product_id": "x:1", "source": "nope", "metric": "m",
    })
    assert r.status_code == 400


def test_pause_unknown_product_404(client):
    r = client.post("/api/products/pause", params={"product_id": "nope:1"})
    assert r.status_code == 404


def test_series_unknown_product_404(client):
    r = client.get("/api/products/series", params={"product_id": "nope:1"})
    assert r.status_code == 404


def test_series_returns_points_and_baseline(client, tmp_db):
    client.post("/api/products", json={
        "product_id": "ecommerce:P1", "source": "ecommerce_demo", "metric": "price",
    })
    from tools.helpers import get_db
    get_db().insert_raw("ecommerce:P1", "price", 50.0, "2026-08-29T09:00:00")
    get_db().insert_raw("ecommerce:P1", "price", 55.0, "2026-08-30T09:00:00")
    d = client.get("/api/products/series", params={
        "product_id": "ecommerce:P1", "days": 30,
    }).json()
    assert d["metric"] == "price"
    assert len(d["points"]) == 2
    assert d["points"][0]["value"] == 50.0


def test_alerts_api_filters(client, tmp_db):
    from tools.helpers import get_db
    get_db().insert_alert("ecommerce:P1", "price_drop", "critical", "d1")
    get_db().insert_alert("github:react", "version_upgrade", "info", "d2")
    d = client.get("/api/alerts", params={"days": 7, "severity": "critical"}).json()
    assert len(d["alerts"]) == 1
    assert d["alerts"][0]["notifications"] == []
    d = client.get("/api/alerts", params={"days": 7}).json()
    assert len(d["alerts"]) == 2


def test_notifications_api(client, tmp_db):
    from tools.helpers import get_db
    get_db().insert_alert("ecommerce:P1", "price_drop", "critical", "d")
    alert_id = get_db().execute("SELECT id FROM alerts")[0]["id"]
    get_db().insert_notification_log(alert_id, "ecommerce:P1", "console", True, message="m")
    d = client.get("/api/notifications", params={"days": 7}).json()
    assert d["summary"]["total_attempts"] == 1
    assert len(d["logs"]) == 1


def test_hitl_decision_unknown_404(client):
    r = client.post("/api/hitl/deadbeef/decision", json={"decision": "approve"})
    assert r.status_code == 404


def test_hitl_decision_invalid_422(client):
    from webapp.hitl import PendingRegistry
    reg = PendingRegistry(timeout_minutes=5)
    run = reg.add(object(), "task", [])
    from webapp.hitl import TaskRunner
    client.app.state.registry, client.app.state.runner = reg, None
    r = client.post(f"/api/hitl/{run.token}/decision", json={"decision": "maybe"})
    assert r.status_code == 422  # pydantic pattern 校验拒绝


def test_scheduler_web_registers_jobs(tmp_db):
    from tools.helpers import get_db
    get_db().upsert_product("ecommerce:P1", "ecommerce_demo", {}, "price")
    from webapp.scheduler_web import build_web_scheduler
    from types import SimpleNamespace
    runner = SimpleNamespace(submit_check=lambda task: None)
    sched = build_web_scheduler(runner)
    jobs = sched.get_jobs()
    assert len(jobs) == 1
    assert jobs[0].id == "web-check-ecommerce-P1"
    sched.shutdown(wait=False)


def test_serve_flag_is_registered(monkeypatch):
    import main
    monkeypatch.setattr("sys.argv", ["main.py"])  # isolate from pytest's argv
    args = main.parse_args()
    assert hasattr(args, "serve")


@pytest.fixture
def no_webhook(monkeypatch):
    monkeypatch.setattr("tools.notifier.config.FLYBOOK_WEBHOOK_URL", "")
    monkeypatch.setattr("tools.notifier.config.DINGTALK_WEBHOOK_URL", "")


def test_check_pending_approve_flow(client, no_webhook, tmp_db):
    """注册产品 → 触发巡检 → critical 中断进队列 → 浏览器 approve → 告警入库并通知。"""
    from test_agent_hitl import build_agent

    # 注入假 LLM：巡检必然创建一条 critical 告警
    client.app.state.runner._agent_factory = lambda: build_agent(
        [{"product_id": "ecommerce:H1", "severity": "critical",
          "detail": "价格暴跌", "alert_type": "price_drop"}]
    )
    client.post("/api/products", json={
        "product_id": "ecommerce:H1", "source": "ecommerce_demo", "metric": "price",
    })
    r = client.post("/api/products/check", params={"product_id": "ecommerce:H1"})
    assert r.json()["submitted"] is True

    # 轮询待确认队列
    token = None
    for _ in range(100):
        pend = client.get("/api/hitl/pending").json()["pending"]
        if pend:
            token = pend[0]["token"]
            break
        time.sleep(0.1)
    assert token, "巡检应在 HITL 门暂停"

    # 概览应显示待确认
    d = client.get("/api/overview").json()
    assert d["pending_count"] == 1

    # 浏览器 approve → run 恢复 → notify（webhook 未配置 → console fallback 落库）
    r = client.post(f"/api/hitl/{token}/decision", json={"decision": "approve"})
    assert r.status_code == 200
    from tools.helpers import get_db
    db = get_db()
    assert len(db.execute("SELECT * FROM alerts")) == 1
    logs = db.execute("SELECT * FROM notification_logs")
    assert any(row["channel"] == "console" and row["success"] == 1 for row in logs)
    assert db.eval_summary(7)["total_runs"] == 1
    assert client.get("/api/hitl/pending").json()["pending"] == []


def test_check_pending_reject_flow(client, no_webhook, tmp_db):
    from test_agent_hitl import build_agent

    client.app.state.runner._agent_factory = lambda: build_agent(
        [{"product_id": "ecommerce:H2", "severity": "critical",
          "detail": "价格暴跌", "alert_type": "price_drop"}]
    )
    client.post("/api/products", json={
        "product_id": "ecommerce:H2", "source": "ecommerce_demo", "metric": "price",
    })
    client.post("/api/products/check", params={"product_id": "ecommerce:H2"})
    token = None
    for _ in range(100):
        pend = client.get("/api/hitl/pending").json()["pending"]
        if pend:
            token = pend[0]["token"]
            break
        time.sleep(0.1)
    assert token
    r = client.post(f"/api/hitl/{token}/decision", json={"decision": "reject"})
    assert r.status_code == 200
    # 告警已入库但未通知（rejected 路径不发送）
    from tools.helpers import get_db
    db = get_db()
    assert len(db.execute("SELECT * FROM alerts")) == 1
    assert db.execute("SELECT * FROM notification_logs") == []
    # 重复决策 → 409/404（token 已消费）
    r = client.post(f"/api/hitl/{token}/decision", json={"decision": "reject"})
    assert r.status_code == 404


def test_hitl_timeout_auto_rejects(client, no_webhook, tmp_db, monkeypatch):
    """超时后 pending 被自动拒绝（resume(False)），队列清空。"""
    from test_agent_hitl import build_agent

    client.app.state.runner._agent_factory = lambda: build_agent(
        [{"product_id": "ecommerce:H3", "severity": "critical",
          "detail": "价格暴跌", "alert_type": "price_drop"}]
    )
    client.post("/api/products", json={
        "product_id": "ecommerce:H3", "source": "ecommerce_demo", "metric": "price",
    })
    client.post("/api/products/check", params={"product_id": "ecommerce:H3"})
    for _ in range(100):
        pend = client.get("/api/hitl/pending").json()["pending"]
        if pend:
            break
        time.sleep(0.1)
    from webapp.hitl import PendingRegistry
    expired = client.app.state.registry.expire_overdue()
    # 构造一个过期时刻：直接调用 expire_overdue(now=将来) 等效超时触发
    from datetime import datetime, timedelta
    expired2 = client.app.state.registry.expire_overdue(now=datetime.now() + timedelta(minutes=60))
    assert len(expired) == 1 or len(expired2) == 1
    assert client.get("/api/hitl/pending").json()["pending"] == []
