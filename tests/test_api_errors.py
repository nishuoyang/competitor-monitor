"""错误封套与错误码（api-spec 6.4）。"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.errors import _DEFAULT_STATUS, ApiError, ErrorCode


@pytest.fixture
def app(tmp_db):
    """在真实应用上挂几条测试路由，避免为测错误处理另造一个应用。

    ``tmp_db`` 不能省：应用 lifespan 会读 ``hitl_pending`` 并尝试重排排队作业，
    没有它就会摸到真实的 ``data/monitor.db``。
    """
    app = create_app()

    @app.get("/__test/echo")
    def echo(limit: int = 5):
        return {"limit": limit}

    @app.get("/__test/domain-error")
    def domain_error():
        raise ApiError(
            ErrorCode.PRODUCT_NOT_FOUND,
            "产品不存在: github:foo/bar",
            details={"product_id": "github:foo/bar"},
        )

    @app.get("/__test/crash")
    def crash():
        raise RuntimeError("boom at /srv/app/internal.py")

    return app


def test_every_error_code_has_a_default_status():
    assert set(_DEFAULT_STATUS) == set(ErrorCode)


@pytest.mark.parametrize(
    ("code", "status"),
    [
        (ErrorCode.INVALID_ARGUMENT, 400),
        (ErrorCode.UNAUTHORIZED, 401),
        (ErrorCode.PRODUCT_NOT_FOUND, 404),
        (ErrorCode.RUN_NOT_FOUND, 404),
        (ErrorCode.REPORT_NOT_FOUND, 404),
        (ErrorCode.RUN_NOT_CANCELLABLE, 409),
        (ErrorCode.APPROVAL_ALREADY_DECIDED, 409),
        (ErrorCode.APPROVAL_EXPIRED, 410),
        (ErrorCode.RATE_LIMITED, 429),
        (ErrorCode.QUEUE_FULL, 429),
        (ErrorCode.INTERNAL, 500),
    ],
)
def test_default_status_per_code(code, status):
    assert ApiError(code, "x").status == status


def test_unknown_error_code_is_rejected():
    with pytest.raises(ValueError):
        ApiError("NOT_IN_THE_SPEC", "x")


def test_domain_error_renders_envelope_and_echoes_request_id(app):
    with TestClient(app) as client:
        response = client.get(
            "/__test/domain-error", headers={"X-Request-Id": "req-abc123"}
        )

    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "PRODUCT_NOT_FOUND"
    assert body["error"]["message"] == "产品不存在: github:foo/bar"
    assert body["error"]["request_id"] == "req-abc123"
    assert body["error"]["details"] == {"product_id": "github:foo/bar"}
    assert response.headers["x-request-id"] == "req-abc123"


def test_generated_request_id_is_returned(app):
    with TestClient(app) as client:
        response = client.get("/__test/echo")

    assert response.status_code == 200
    assert len(response.headers["x-request-id"]) == 8


def test_request_id_is_sanitized(app):
    with TestClient(app) as client:
        response = client.get(
            "/__test/echo", headers={"X-Request-Id": "bad value<script>"}
        )

    # 只保留字母数字与 -_，长度截断到 64；空格与尖括号被丢弃
    assert response.headers["x-request-id"] == "badvaluescript"


def test_validation_failure_is_400_invalid_argument(app):
    with TestClient(app) as client:
        response = client.get("/__test/echo", params={"limit": "not-a-number"})

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "INVALID_ARGUMENT"
    assert error["details"]["errors"]
    assert error["details"]["errors"][0]["loc"] == ["query", "limit"]
    # 不回显原始输入，避免把敏感内容写进错误响应
    assert "not-a-number" not in json.dumps(error, ensure_ascii=False)


def test_unexpected_error_hides_internals(app):
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/__test/crash")

    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "INTERNAL"
    assert error["message"] == "服务内部错误"
    # 500 由 ServerErrorMiddleware 渲染，request_id 仍须与本次请求一致
    assert error["request_id"] == response.headers["x-request-id"]
    assert "internal.py" not in response.text
    assert "RuntimeError" not in response.text


def test_status_and_headers_can_be_overridden():
    response = ApiError(
        ErrorCode.RATE_LIMITED, "请求过于频繁", headers={"Retry-After": "5"}
    ).to_response("rid-1")

    assert response.status_code == 429
    assert response.headers["retry-after"] == "5"
    assert response.headers["x-request-id"] == "rid-1"
