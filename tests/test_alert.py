"""Alert tools tests: creation, dedup, duplicate check."""

from __future__ import annotations

from tools.alert import check_duplicate_alert, create_alert


def test_create_alert(tmp_db):
    r = create_alert("p", "warning", "detail here", alert_type="price_drop")
    assert r["created"] is True
    assert r["alert_id"] > 0
    rows = tmp_db.execute("SELECT * FROM alerts")
    assert len(rows) == 1
    assert rows[0]["severity"] == "warning"


def test_create_alert_dedup(tmp_db):
    r1 = create_alert("p", "warning", "d1", alert_type="price_drop")
    r2 = create_alert("p", "warning", "d2", alert_type="price_drop")
    assert r1["created"] is True
    assert r2["created"] is False
    assert r2["suppressed"] is True
    assert r2["existing_alert_id"] == r1["alert_id"]
    # only one row written
    assert len(tmp_db.execute("SELECT * FROM alerts")) == 1


def test_create_alert_different_type_not_deduped(tmp_db):
    create_alert("p", "warning", "d1", alert_type="price_drop")
    r = create_alert("p", "warning", "d2", alert_type="rating_drop")
    assert r["created"] is True


def test_create_alert_different_product_not_deduped(tmp_db):
    create_alert("p1", "warning", "d1", alert_type="price_drop")
    r = create_alert("p2", "warning", "d2", alert_type="price_drop")
    assert r["created"] is True


def test_check_duplicate_alert(tmp_db):
    assert check_duplicate_alert("p", "price_drop")["is_duplicate"] is False
    create_alert("p", "warning", "d1", alert_type="price_drop")
    r = check_duplicate_alert("p", "price_drop")
    assert r["is_duplicate"] is True
    assert r["existing_alert_id"] > 0
