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
    products_page = client.get("/products").text
    assert "products-tbody" in products_page
    assert 'value="ecommerce_feed"' in products_page
    assert 'value="ecommerce_jsonld"' in products_page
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
    from datetime import datetime, timedelta

    from tools.helpers import get_db
    # Relative timestamps: fixed dates drift out of the days=30 window below.
    ts = [
        (datetime.now() - timedelta(days=2)).isoformat(timespec="seconds"),
        (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds"),
    ]
    get_db().insert_raw("ecommerce:P1", "price", 50.0, ts[0])
    get_db().insert_raw("ecommerce:P1", "price", 55.0, ts[1])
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
    runner = SimpleNamespace(
        submit_check=lambda task, product_id=None, hitl_policy="web_queue": None
    )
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


def test_appstore_api_add_remove_and_overview(client, tmp_db, monkeypatch):
    from collectors import appstore_collector as module

    monkeypatch.setattr(
        module.AppStoreCollector,
        "_get_json",
        lambda self, url: {
            "results": [{
                "averageUserRating": 4.2,
                "userRatingCount": 100,
                "trackName": "Demo App",
                "artworkUrl100": "https://example.com/icon.jpg",
            }]
        },
    )
    r = client.post("/api/appstore/apps", json={"input": "123", "country": "cn"})
    assert r.status_code == 200
    assert client.post(
        "/api/appstore/apps", json={"input": "not-an-id", "country": "cn"}
    ).status_code == 400

    apps = client.get("/api/appstore/apps").json()["apps"]
    assert apps[0]["app_id"] == "123"
    assert apps[0]["name"] == "Demo App"
    assert apps[0]["rating"] == 4.2
    assert apps[0]["rating_count"] == 100
    assert apps[0]["registered"] is False
    assert apps[0]["scheduler_running"] is False

    overview = client.get("/api/appstore/overview", params={"window": "1h"}).json()
    assert overview["apps"][0]["rating"] == 4.2

    r = client.post("/api/appstore/apps/register", params={"app_id": "123"})
    assert r.status_code == 200
    assert tmp_db.list_products(active_only=False)[0]["product_id"] == "appstore:123"
    apps = client.get("/api/appstore/apps").json()["apps"]
    assert apps[0]["registered"] is True

    r = client.post("/api/appstore/apps/remove", params={"app_id": "123"})
    assert r.status_code == 200


def test_appstore_remove_unknown_app_id_404(client):
    r = client.post("/api/appstore/apps/remove", params={"app_id": "missing"})

    assert r.status_code == 404
    assert r.json()["detail"] == "App Store app not found: missing"


def test_appstore_add_collector_failure_returns_502(client, monkeypatch):
    from collectors import appstore_collector as module
    from collectors.base import CollectorError

    def fail_collect(self, app_id, country="cn"):
        raise CollectorError("temporary upstream failure")

    monkeypatch.setattr(module.AppStoreCollector, "collect", fail_collect)

    r = client.post("/api/appstore/apps", json={"input": "123", "country": "cn"})

    assert r.status_code == 502
    assert r.json()["detail"] == "temporary upstream failure"


def test_appstore_page_renders(client):
    page = client.get("/appstore")

    assert page.status_code == 200
    assert "appstore-grid" in page.text
    assert "appstore-window" in page.text
    assert "btn-add-appstore" in page.text
    assert "appstore.js" in page.text


def test_create_app_scheduler_disabled_does_not_start_appstore_scheduler(
    tmp_db, monkeypatch
):
    from webapp.appstore_scheduler import AppStoreLiveScheduler

    started = []
    monkeypatch.setattr(
        AppStoreLiveScheduler,
        "start",
        lambda self: started.append(self),
    )
    monkeypatch.setattr(
        "webapp.scheduler_web.start_scheduler",
        lambda runner: pytest.fail("web scheduler should stay disabled"),
    )

    app = create_app(scheduler_enabled=False, timeout_minutes=5)
    with TestClient(app):
        assert app.state.scheduler is None
        assert app.state.appstore_scheduler is None
        assert started == []


def test_appstore_scheduler_stops_after_test_client_exit(tmp_db, monkeypatch):
    import threading
    from types import SimpleNamespace

    monkeypatch.setattr(
        "webapp.scheduler_web.start_scheduler",
        lambda runner: SimpleNamespace(shutdown=lambda wait=False: None),
    )
    before = {
        thread.ident
        for thread in threading.enumerate()
        if thread.name.startswith("APScheduler")
    }

    app = create_app(scheduler_enabled=True, timeout_minutes=5)
    with TestClient(app):
        scheduler = app.state.appstore_scheduler
        assert scheduler is not None
        assert scheduler.scheduler.running is True
        assert scheduler.scheduler.get_job("appstore-cleanup") is not None

    after = {
        thread.ident
        for thread in threading.enumerate()
        if thread.name.startswith("APScheduler")
    }
    assert scheduler.scheduler.running is False
    assert scheduler.scheduler.get_jobs() == []
    assert after <= before


def test_hitl_pending_includes_explanation(client, tmp_db):
    """待确认队列必须把解释透出给前端。"""
    import time

    alerts = [{
        "product_id": "github:facebook/react",
        "severity": "critical",
        "detail": "版本回滚",
        "alert_id": 77,
        "suppressed": False,
        "escalated": False,
        "explanation": {
            "facts": [{"text": "版本回退", "evidence_index": 0}],
            "inference": "可能因线上事故回滚",
            "sources": [],
        },
    }]

    class _StubAgent:
        def run(self, task, product_id=None):
            return "报告", alerts

        def resume(self, decision):
            return "报告"

    client.app.state.runner._agent_factory = lambda: _StubAgent()
    client.post("/api/products", json={
        "product_id": "ecommerce:H1", "source": "ecommerce_demo", "metric": "price",
    })
    client.post("/api/products/check", params={"product_id": "ecommerce:H1"})

    pend = []
    for _ in range(100):
        pend = client.get("/api/hitl/pending").json()["pending"]
        if pend:
            break
        time.sleep(0.1)
    assert pend, "巡检应进入 HITL 队列"
    assert pend[0]["alerts"][0]["explanation"]["inference"] == "可能因线上事故回滚"


def test_overview_exposes_recent_checks(client, tmp_db):
    tmp_db.insert_eval_run(
        "task", True, None, 0, 1234, product_id="github:a/b",
        collection_ok=False, error_summary="SSL CERTIFICATE_VERIFY_FAILED",
    )
    d = client.get("/api/overview").json()
    checks = d["recent_checks"]
    assert checks[0]["product_id"] == "github:a/b"
    assert checks[0]["collection_ok"] is False
    assert "CERTIFICATE_VERIFY_FAILED" in checks[0]["error_summary"]
    assert checks[0]["latency_ms"] == 1234


def test_submit_check_passes_product_id(client, tmp_db):
    """立即巡检必须把 product_id 传给 agent.run。"""
    import time

    seen = {}

    class _StubAgent:
        def run(self, task, product_id=None):
            seen["product_id"] = product_id
            return "报告", []

    client.app.state.runner._agent_factory = lambda: _StubAgent()
    client.post("/api/products", json={
        "product_id": "ecommerce:H9", "source": "ecommerce_demo", "metric": "price",
    })
    client.post("/api/products/check", params={"product_id": "ecommerce:H9"})
    for _ in range(100):
        if seen:
            break
        time.sleep(0.05)
    assert seen.get("product_id") == "ecommerce:H9"
def test_static_assets_are_versioned(client, tmp_db):
    """静态资源必须带非空版本戳，否则浏览器会继续跑上一次加载的旧 JS。"""
    import re

    html = client.get("/").text
    versions = re.findall(r"/static/[^\"']+?\?v=([^\"'&]*)", html)
    assert versions, "页面里应至少引用一个带版本戳的静态资源"
    assert all(v.isdigit() and v != "0" for v in versions), versions
