"""对外契约模型（api-spec 4.1 / 5.1 / 5.2 / 5.3）。"""

from __future__ import annotations

from datetime import datetime

import pytest
from pydantic import ValidationError

from api.schemas import (
    AlertOut,
    ApprovalDecisionIn,
    ApprovalImpact,
    ApprovalOut,
    ErrorDetail,
    ErrorResponse,
    HitlPolicy,
    ProductOut,
    RunCreateIn,
    RunLinks,
    RunOut,
)
from service.jobstore import RunSource, RunStatus


def _links() -> RunLinks:
    return RunLinks(
        self_="/v1/runs/run-1",
        events="/v1/runs/run-1/events",
        report="/v1/runs/run-1/report",
        alerts="/v1/runs/run-1/alerts",
    )


def _run(**overrides) -> RunOut:
    payload = {
        "run_id": "run-1",
        "status": "queued",
        "task": "检查 github:facebook/react",
        "source": "api",
        "created_at": datetime(2026, 11, 28, 15, 30),
        "links": _links(),
    }
    payload.update(overrides)
    return RunOut(**payload)


# --- 提交请求 -------------------------------------------------------------

def test_run_create_requires_product_or_task():
    with pytest.raises(ValidationError):
        RunCreateIn()


def test_run_create_accepts_either_target():
    assert RunCreateIn(product_id="github:facebook/react").task is None
    assert RunCreateIn(task="检查价格").product_id is None


def test_run_create_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        RunCreateIn(task="x", unexpected_field=1)


def test_run_create_rejects_unknown_hitl_policy():
    with pytest.raises(ValidationError):
        RunCreateIn(task="x", hitl_policy="yolo")

    assert RunCreateIn(task="x").hitl_policy is None
    assert RunCreateIn(task="x", hitl_policy="web_queue").hitl_policy is HitlPolicy.WEB_QUEUE


def test_run_create_trims_nothing_but_bounds_length():
    with pytest.raises(ValidationError):
        RunCreateIn(product_id="p" * 201)


# --- run 响应 -------------------------------------------------------------

def test_run_out_uses_spec_field_names():
    payload = _run().model_dump(mode="json", by_alias=True)

    assert payload["status"] == "queued"
    assert payload["source"] == "api"
    assert payload["approval"] is None
    assert payload["_links"]["self"] == "/v1/runs/run-1"
    assert payload["metrics"] == {
        "tool_calls": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "latency_ms": 0,
    }


def test_run_out_accepts_spec_shaped_payload():
    """从 JSON 形状（``_links`` / ``self``）反序列化，便于回放与测试。"""
    run = RunOut.model_validate({
        "run_id": "run-2",
        "status": "succeeded",
        "product_id": "github:facebook/react",
        "task": "t",
        "source": "scheduler",
        "created_at": "2026-11-28T15:30:00",
        "started_at": "2026-11-28T15:30:01",
        "finished_at": "2026-11-28T15:30:09",
        "approval": None,
        "metrics": {"tool_calls": 3, "prompt_tokens": 10,
                    "completion_tokens": 20, "latency_ms": 8000},
        "error": None,
        "_links": {
            "self": "/v1/runs/run-2",
            "events": "/v1/runs/run-2/events",
            "report": "/v1/runs/run-2/report",
            "alerts": "/v1/runs/run-2/alerts",
        },
    })

    assert run.status is RunStatus.SUCCEEDED
    assert run.source is RunSource.SCHEDULER
    assert run.started_at == datetime(2026, 11, 28, 15, 30, 1)


def test_run_out_keeps_approval_only_when_present():
    run = _run(
        status="waiting_hitl",
        approval={"token": "9f3a", "expires_at": "2026-11-28T16:00:00", "pending_alerts": 2},
    )
    payload = run.model_dump(mode="json", by_alias=True)
    assert payload["approval"] == {
        "token": "9f3a",
        "expires_at": "2026-11-28T16:00:00",
        "pending_alerts": 2,
    }


def test_internal_status_is_not_a_valid_public_value():
    with pytest.raises(ValidationError):
        _run(status="paused")


# --- 审批 -----------------------------------------------------------------

def test_approval_decision_accepts_batch_and_per_alert():
    whole = ApprovalDecisionIn(decision="approve")
    assert whole.alert_ids is None and whole.reason is None

    scoped = ApprovalDecisionIn(decision="reject", alert_ids=[42], reason="确认调价")
    assert scoped.alert_ids == [42]


def test_approval_decision_rejects_unknown_verdict():
    with pytest.raises(ValidationError):
        ApprovalDecisionIn(decision="maybe")


def test_approval_out_seconds_remaining_is_required():
    with pytest.raises(ValidationError):
        ApprovalOut(
            token="tok", task="t",
            created_at="2026-11-28T15:30:00",
            expires_at="2026-11-28T16:00:00",
            timeout_minutes=30, timeout_consequence="超时自动拒绝",
            impact=ApprovalImpact(),
        )


# --- 产品与告警 -----------------------------------------------------------

def test_product_out_parses_registry_row():
    product = ProductOut.model_validate({
        "product_id": "github:facebook/react",
        "source": "github",
        "args": {"owner": "facebook", "repo": "react"},
        "metric": "latest_version",
        "active": 1,
        "created_at": "2026-11-28T15:30:00",
    })
    assert product.active is True
    assert product.created_at.year == 2026


def test_alert_out_defaults_to_empty_notifications():
    alert = AlertOut.model_validate({
        "alert_id": 42,
        "product_id": "github:facebook/react",
        "alert_type": "price_drop",
        "severity": "critical",
        "detail": "价格下跌 40%",
        "created_at": "2026-11-28T15:30:00",
    })
    assert alert.notifications == []


# --- 错误封套 -------------------------------------------------------------

def test_error_response_shape():
    payload = ErrorResponse(
        error=ErrorDetail(
            code="RUN_NOT_FOUND", message="run 不存在",
            request_id="5f2c8a91", details={"run_id": "run-9"},
        )
    ).model_dump(mode="json")

    assert payload == {
        "error": {
            "code": "RUN_NOT_FOUND",
            "message": "run 不存在",
            "request_id": "5f2c8a91",
            "details": {"run_id": "run-9"},
        }
    }
