"""``/v1/approvals``：待决策列表、详情、决策与审计（api-spec 5.2 / 6.2）。

核心验收：没有 stdin 也能走完 提交 → waiting_hitl → approve → succeeded，
且 ``alert_decisions.decided_by == "api"``。
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

import config
from api.app import create_app
from service import jobstore
from tools.helpers import get_db


class ApprovalStubAgent:
    """暂停在 HITL 门的假 agent，resume 时把 run 推到终态。"""

    def __init__(self, alerts: list[dict]) -> None:
        self.alerts = alerts
        self.thread_id = ""
        self.run_id: str | None = None
        self.resume_payloads: list[object] = []

    def run(self, task, product_id=None, *, run_id=None, thread_id=None,
            source=None, cancel_check=None):
        self.thread_id = thread_id
        self.run_id = run_id
        db = get_db()
        db.start_agent_run(
            run_id=run_id, thread_id=thread_id, task=task,
            product_id=product_id, source=source or "cli",
        )
        db.update_agent_run(run_id, status="paused")
        return "待审批", self.alerts

    def resume(self, decision, *, thread_id=None, task=None):
        self.resume_payloads.append(decision)
        approved = (
            decision.get("decision") == "approve"
            if isinstance(decision, dict) else bool(decision)
        )
        get_db().update_agent_run(
            self.run_id, status="approved" if approved else "rejected"
        )
        return "已处理"


def _critical(alert_id: int, product_id: str = "ecommerce:P1") -> dict:
    return {
        "alert_id": alert_id,
        "product_id": product_id,
        "severity": "critical",
        "detail": "价格暴跌",
        "alert_type": "price_drop",
    }


@pytest.fixture
def client(tmp_db, monkeypatch):
    monkeypatch.setattr(config, "API_AUTH_ENABLED", False)
    with TestClient(create_app()) as c:
        yield c


def submit_pending(client, alerts: list[dict]) -> tuple[str, str, ApprovalStubAgent]:
    agent = ApprovalStubAgent(alerts)
    client.app.state.runner._agent_factory = lambda: agent
    run_id = client.post(
        "/v1/runs", json={"task": "需要人工确认", "hitl_policy": "web_queue"}
    ).json()["run_id"]

    deadline = time.monotonic() + 5
    body = client.get(f"/v1/runs/{run_id}").json()
    while body.get("approval") is None and time.monotonic() < deadline:
        time.sleep(0.02)
        body = client.get(f"/v1/runs/{run_id}").json()
    assert body["approval"] is not None
    return run_id, body["approval"]["token"], agent


def test_pending_list_and_detail(client, tmp_db):
    run_id, token, _agent = submit_pending(client, [_critical(7), _critical(8, "ecommerce:P2")])

    listing = client.get("/v1/approvals").json()
    assert listing["count"] == 1
    item = listing["items"][0]
    assert item["token"] == token
    assert item["status"] == "pending"
    assert item["seconds_remaining"] > 0
    assert item["timeout_minutes"] >= 1
    assert "自动拒绝" in item["timeout_consequence"]
    assert item["impact"] == {
        "critical_count": 2,
        "total_count": 2,
        "products": ["ecommerce:P1", "ecommerce:P2"],
    }

    detail = client.get(f"/v1/approvals/{token}").json()
    assert detail["token"] == token
    assert {a["alert_id"] for a in detail["alerts"]} == {7, 8}
    assert detail["alerts"][0]["severity"] == "critical"


def test_approve_completes_run_and_audits_api_actor(client, tmp_db):
    run_id, token, agent = submit_pending(client, [_critical(7)])

    response = client.post(
        f"/v1/approvals/{token}",
        json={"decision": "approve", "reason": "确认调价"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "approved"
    assert body["run_id"] == run_id
    assert body["run_status"] == "succeeded"
    # 无 stdin 全链路：决策后 run 直接到终态
    assert client.get(f"/v1/runs/{run_id}").json()["status"] == "succeeded"
    assert agent.resume_payloads == [True]

    decisions = tmp_db.list_alert_decisions(limit=10)
    assert decisions[0]["decided_by"] == "api"
    assert decisions[0]["decision"] == "approve"
    assert decisions[0]["reason"] == "确认调价"
    assert client.get("/v1/approvals").json()["count"] == 0


def test_reject_maps_run_to_succeeded(client, tmp_db):
    """拒绝的是“发通知”，巡检本身成功——对外状态必须是 succeeded。"""
    run_id, token, agent = submit_pending(client, [_critical(7)])

    response = client.post(f"/v1/approvals/{token}", json={"decision": "reject"})

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert response.json()["run_status"] == "succeeded"
    assert client.get(f"/v1/runs/{run_id}").json()["status"] == "succeeded"
    assert agent.resume_payloads == [False]
    assert tmp_db.list_alert_decisions(limit=10)[0]["decision"] == "reject"


def test_per_alert_decision_does_not_reject_the_batch(client, tmp_db):
    """只拒 7：批决策按 approve 走，其余告警不被连坐。"""
    _run_id, token, agent = submit_pending(client, [_critical(7), _critical(8)])

    response = client.post(
        f"/v1/approvals/{token}",
        json={"decision": "reject", "alert_ids": [7], "reason": "只拒这一条"},
    )

    assert response.status_code == 200
    assert agent.resume_payloads == [
        {"decision": "approve", "alert_decisions": {"7": "reject"}}
    ]
    decisions = {d["alert_id"]: d["decision"] for d in tmp_db.list_alert_decisions(limit=10)}
    assert decisions == {7: "reject", 8: "approve"}


def test_second_decision_is_409(client):
    _run_id, token, _agent = submit_pending(client, [_critical(7)])
    assert client.post(f"/v1/approvals/{token}", json={"decision": "approve"}).status_code == 200

    again = client.post(f"/v1/approvals/{token}", json={"decision": "approve"})

    assert again.status_code == 409
    assert again.json()["error"]["code"] == "APPROVAL_ALREADY_DECIDED"


def test_get_decided_token_is_409(client):
    _run_id, token, _agent = submit_pending(client, [_critical(7)])
    client.post(f"/v1/approvals/{token}", json={"decision": "approve"})

    response = client.get(f"/v1/approvals/{token}")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "APPROVAL_ALREADY_DECIDED"


def test_unknown_token_is_404(client):
    response = client.get("/v1/approvals/deadbeef")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "APPROVAL_NOT_FOUND"


def test_expired_token_is_410(client, tmp_db):
    _run_id, token, _agent = submit_pending(client, [_critical(7)])
    # 模拟超时循环已处理：内存移除 + DB 落 expired
    client.app.state.registry.pop(token)
    tmp_db.execute(
        "UPDATE hitl_pending SET status = 'expired' WHERE token = ?", (token,)
    )

    response = client.post(f"/v1/approvals/{token}", json={"decision": "approve"})

    assert response.status_code == 410
    assert response.json()["error"]["code"] == "APPROVAL_EXPIRED"


def test_decision_rejects_unknown_verdict(client):
    _run_id, token, _agent = submit_pending(client, [_critical(7)])

    response = client.post(f"/v1/approvals/{token}", json={"decision": "maybe"})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_ARGUMENT"


class RestoredAgent:
    """进程重启后新建的 agent：只按 thread_id 找回 run 并收尾。"""

    def resume(self, decision, *, thread_id=None, task=None):
        row = jobstore.find_run_by_thread(thread_id)
        assert row is not None
        approved = (
            decision.get("decision") == "approve"
            if isinstance(decision, dict) else bool(decision)
        )
        get_db().update_agent_run(
            row["run_id"], status="approved" if approved else "rejected"
        )
        return "已处理"


def test_restored_pending_is_decidable_without_stdin(client, tmp_db):
    """api-spec 11.8：进程重启后 waiting_hitl 仍可决策。"""
    run_id, token, _agent = submit_pending(client, [_critical(7)])

    registry = client.app.state.registry
    registry.pop(token)                     # 模拟重启：内存队列丢失
    registry._agent_factory = lambda: RestoredAgent()
    restored = registry.restore_from_db()   # 从 hitl_pending 按 thread_id 重建
    assert [r.token for r in restored] == [token]

    response = client.post(f"/v1/approvals/{token}", json={"decision": "approve"})

    assert response.status_code == 200
    assert response.json()["run_id"] == run_id
    assert response.json()["run_status"] == "succeeded"
    assert client.get(f"/v1/runs/{run_id}").json()["status"] == "succeeded"
    assert tmp_db.list_alert_decisions(limit=5)[0]["decided_by"] == "api"
