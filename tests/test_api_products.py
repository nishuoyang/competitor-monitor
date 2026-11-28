"""``/v1/products``：注册、列表、停用（api-spec 5.3）。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import config
from api.app import create_app


@pytest.fixture
def client(tmp_db, monkeypatch):
    monkeypatch.setattr(config, "API_AUTH_ENABLED", False)
    with TestClient(create_app()) as c:
        yield c


def _payload(**overrides):
    body = {
        "product_id": "ecommerce:P1",
        "source": "ecommerce_demo",
        "metric": "price",
        "args": {"sku": "P1"},
    }
    body.update(overrides)
    return body


def test_register_returns_201_and_listed(client):
    response = client.post("/v1/products", json=_payload())

    assert response.status_code == 201
    body = response.json()
    assert body["product_id"] == "ecommerce:P1"
    assert body["source"] == "ecommerce_demo"
    assert body["metric"] == "price"
    assert body["args"] == {"sku": "P1"}
    assert body["active"] is True
    assert body["created_at"]

    listing = client.get("/v1/products").json()
    assert listing["count"] == 1
    assert listing["items"][0]["product_id"] == "ecommerce:P1"


def test_reregister_is_an_update_not_a_duplicate(client):
    assert client.post("/v1/products", json=_payload()).status_code == 201

    again = client.post("/v1/products", json=_payload(metric="rating"))

    assert again.status_code == 200
    assert again.json()["metric"] == "rating"
    assert client.get("/v1/products").json()["count"] == 1


def test_product_id_must_have_source_prefix(client):
    response = client.post("/v1/products", json=_payload(product_id="no-prefix"))

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_ARGUMENT"
    assert "source:xxx" in response.json()["error"]["message"]


def test_private_feed_url_is_rejected(client):
    response = client.post(
        "/v1/products",
        json=_payload(
            product_id="ecommerce:evil",
            source="ecommerce_feed",
            args={"feed_url": "http://169.254.169.254/latest/meta-data"},
        ),
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_ARGUMENT"


def test_unknown_source_is_rejected(client):
    response = client.post("/v1/products", json=_payload(source="not-a-source"))

    assert response.status_code == 400
    assert "Unknown collector source" in response.json()["error"]["message"]


def test_deactivate_keeps_history(client):
    client.post("/v1/products", json=_payload())

    response = client.delete(
        "/v1/products", params={"product_id": "ecommerce:P1"}
    )

    assert response.status_code == 200
    assert response.json() == {"product_id": "ecommerce:P1", "active": False}
    assert client.get("/v1/products").json()["count"] == 0
    history = client.get("/v1/products", params={"active_only": "false"}).json()
    assert history["count"] == 1
    assert history["items"][0]["active"] is False


def test_deactivate_unknown_product_is_404(client):
    response = client.delete(
        "/v1/products", params={"product_id": "ecommerce:ghost"}
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "PRODUCT_NOT_FOUND"
    assert response.json()["error"]["details"]["product_id"] == "ecommerce:ghost"


def test_deactivate_requires_query_parameter(client):
    response = client.delete("/v1/products")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_ARGUMENT"
