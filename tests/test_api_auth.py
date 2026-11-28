"""``/v1`` 鉴权与限流（api-spec 6.5）。

默认开启、失败关闭；探针与文档放行；限流复用 ``service.rate_limit.RateLimiter``。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import config
from api.app import create_app


@pytest.fixture
def build_app(tmp_db, monkeypatch):
    def _build(keys: str = "key-a,key-b", enabled: bool = True, limit: int = 120):
        monkeypatch.setattr(config, "API_AUTH_ENABLED", enabled)
        monkeypatch.setattr(config, "API_KEYS", keys)
        monkeypatch.setattr(config, "API_RATE_LIMIT_PER_MINUTE", limit)
        return create_app()

    return _build


def test_missing_key_is_401(build_app):
    with TestClient(build_app()) as client:
        response = client.get("/v1/runs")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"
    assert response.headers["www-authenticate"] == "Bearer"


def test_wrong_key_is_401(build_app):
    with TestClient(build_app()) as client:
        response = client.get("/v1/runs", headers={"X-API-Key": "not-a-key"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"


def test_each_configured_key_works(build_app):
    with TestClient(build_app()) as client:
        assert client.get("/v1/runs", headers={"X-API-Key": "key-a"}).status_code == 200
        assert client.get("/v1/runs", headers={"X-API-Key": "key-b"}).status_code == 200


def test_bearer_token_is_accepted(build_app):
    with TestClient(build_app()) as client:
        response = client.get(
            "/v1/runs", headers={"Authorization": "Bearer key-b"}
        )

    assert response.status_code == 200


def test_probes_and_docs_need_no_key(build_app):
    with TestClient(build_app()) as client:
        for path in ("/livez", "/readyz", "/openapi.json", "/docs"):
            assert client.get(path).status_code == 200, path


def test_auth_can_be_disabled_explicitly(build_app):
    with TestClient(build_app(enabled=False, keys="")) as client:
        assert client.get("/v1/runs").status_code == 200


def test_enabled_without_keys_fails_closed(build_app):
    """没配 key 时不能默默放行——否则等于默认裸奔。"""
    with TestClient(build_app(keys="")) as client:
        response = client.get("/v1/runs")

    assert response.status_code == 401
    assert "API_KEYS" in response.json()["error"]["message"]


def test_rate_limit_returns_429_with_retry_after(build_app):
    with TestClient(build_app(limit=1)) as client:
        first = client.get("/v1/runs", headers={"X-API-Key": "key-a"})
        second = client.get("/v1/runs", headers={"X-API-Key": "key-a"})

    assert first.status_code == 200
    assert second.status_code == 429
    assert second.json()["error"]["code"] == "RATE_LIMITED"
    assert second.headers["retry-after"] == "60"


def test_probes_are_not_rate_limited(build_app):
    with TestClient(build_app(limit=1)) as client:
        assert client.get("/livez").status_code == 200
        assert client.get("/readyz").status_code == 200
        assert client.get("/livez").status_code == 200
