"""``/v1/alerts``：跨 run 检索（api-spec 5.3）。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import config
from api.app import create_app


@pytest.fixture
def client(tmp_db, monkeypatch):
    monkeypatch.setattr(config, "API_AUTH_ENABLED", False)
    with TestClient(create_app()) as c:
        yield c


def _insert_alert(
    db,
    *,
    product_id: str = "ecommerce:P1",
    severity: str = "critical",
    created_at: str | None = None,
) -> int:
    stamp = created_at or datetime.now().isoformat(timespec="seconds")
    db.execute(
        "INSERT INTO alerts (product_id, alert_type, severity, detail, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (product_id, "price_drop", severity, "价格暴跌", stamp),
    )
    return db.execute("SELECT id FROM alerts ORDER BY id DESC LIMIT 1")[0]["id"]


def _insert_notification(db, alert_id: int, *, channel="feishu", success=1):
    db.execute(
        "INSERT INTO notification_logs "
        "(alert_id, product_id, channel, success, error, message, sent_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            alert_id, "ecommerce:P1", channel, success, None, "msg",
            datetime.now().isoformat(timespec="seconds"),
        ),
    )


def test_empty_result(client):
    body = client.get("/v1/alerts").json()

    assert body == {"items": [], "count": 0, "days": 7}


def test_alert_carries_notification_audit(client, tmp_db):
    alert_id = _insert_alert(tmp_db)
    _insert_notification(tmp_db, alert_id)

    body = client.get("/v1/alerts").json()

    assert body["count"] == 1
    item = body["items"][0]
    assert item["alert_id"] == alert_id
    assert item["severity"] == "critical"
    assert item["alert_type"] == "price_drop"
    notes = item["notifications"]
    assert [n["channel"] for n in notes] == ["feishu"]
    assert notes[0]["success"] is True
    assert notes[0]["error"] is None
    assert notes[0]["sent_at"]


def test_filters_by_severity_and_product(client, tmp_db):
    _insert_alert(tmp_db, product_id="ecommerce:P1", severity="critical")
    _insert_alert(tmp_db, product_id="ecommerce:P2", severity="warning")

    by_severity = client.get("/v1/alerts", params={"severity": "warning"}).json()
    by_product = client.get("/v1/alerts", params={"product_id": "ecommerce:P1"}).json()

    assert by_severity["count"] == 1
    assert by_severity["items"][0]["severity"] == "warning"
    assert by_product["count"] == 1
    assert by_product["items"][0]["product_id"] == "ecommerce:P1"


def test_days_window_excludes_old_alerts(client, tmp_db):
    old = (datetime.now() - timedelta(days=30)).isoformat(timespec="seconds")
    _insert_alert(tmp_db, created_at=old)
    _insert_alert(tmp_db)

    assert client.get("/v1/alerts", params={"days": 7}).json()["count"] == 1
    assert client.get("/v1/alerts", params={"days": 60}).json()["count"] == 2


def test_invalid_days_is_400(client):
    response = client.get("/v1/alerts", params={"days": 0})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_ARGUMENT"
