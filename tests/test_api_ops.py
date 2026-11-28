"""运维探针 /livez、/readyz 与 OpenAPI 暴露（api-spec 5.4）。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import config
from api.app import create_app
from storage.database import SCHEMA_VERSION


@pytest.fixture
def client(tmp_db):
    with TestClient(create_app()) as c:
        yield c


def test_livez_is_ok(client):
    response = client.get("/livez")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_reports_schema_version(client):
    response = client.get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["db"]["reachable"] is True
    assert body["db"]["schema_version"] == SCHEMA_VERSION
    assert body["db"]["expected_schema_version"] == SCHEMA_VERSION


def test_openapi_exposes_ops_paths(client):
    document = client.get("/openapi.json").json()
    assert {"/livez", "/readyz"} <= set(document["paths"])
    assert document["info"]["title"] == "competitor-monitor API"


def test_readyz_503_when_schema_is_outdated(client, tmp_db):
    tmp_db.execute("UPDATE schema_version SET version = 2 WHERE id = 1")

    response = client.get("/readyz")
    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "INTERNAL"
    assert error["details"]["schema_version"] == 2
    assert error["details"]["expected_schema_version"] == SCHEMA_VERSION


def test_readyz_503_when_db_is_unreachable(monkeypatch, tmp_path):
    from tools import helpers

    helpers.close_db()
    # DB_PATH 指向已存在的目录：sqlite3.connect 会失败，构造不出连接
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path))
    try:
        with TestClient(create_app()) as client:
            response = client.get("/readyz")
        assert response.status_code == 503
        error = response.json()["error"]
        assert error["code"] == "INTERNAL"
        assert error["details"]["reason"] == "数据库不可达"
    finally:
        helpers.close_db()


def test_livez_never_touches_the_database(monkeypatch, tmp_path):
    """DB 不可用时 /livez 仍须 200——探针不能因为数据库挂了而重启进程。"""
    from tools import helpers

    helpers.close_db()
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path))
    try:
        with TestClient(create_app()) as client:
            assert client.get("/livez").status_code == 200
            # 同一个应用里 /readyz 仍应如实报 503
            assert client.get("/readyz").status_code == 503
    finally:
        helpers.close_db()
