"""``/v1/runs``：提交、查询、列表、取消、SSE（api-spec 5.1 / 6.3）。

全部用注入的 stub agent，不访问 LLM / 网络；stub 负责模拟 agent 对
``agent_runs`` 的状态写入，线程池与 HTTP 链路都是真的。
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

import config
from api.app import create_app
from tools.helpers import get_db
from tools.registry import register_product


class StubAgent:
    """按剧本推进 run 状态的假 agent（不跑图、不调 LLM）。"""

    def __init__(
        self,
        *,
        status: str = "done",
        alerts: list[dict] | None = None,
        pre_delay: float = 0.0,
        post_delay: float = 0.0,
        honor_cancel: bool = False,
    ) -> None:
        self.status = status
        self.alerts = alerts or []
        self.pre_delay = pre_delay
        self.post_delay = post_delay
        self.honor_cancel = honor_cancel
        self.thread_id = ""
        self.run_id: str | None = None
        self.seen_source: str | None = None
        self.tasks: list[str] = []

    def run(
        self,
        task,
        product_id=None,
        *,
        run_id=None,
        thread_id=None,
        source=None,
        cancel_check=None,
    ):
        self.thread_id = thread_id
        self.run_id = run_id
        self.seen_source = source
        self.tasks.append(task)
        # pre_delay 期间不动数据库：run 停在 created（排队态）
        if self.pre_delay:
            time.sleep(self.pre_delay)

        db = get_db()
        db.start_agent_run(
            run_id=run_id, thread_id=thread_id, task=task,
            product_id=product_id, source=source or "cli",
        )

        if self.honor_cancel:
            deadline = time.monotonic() + max(self.post_delay, 0.1)
            while time.monotonic() < deadline:
                if cancel_check is not None and cancel_check():
                    db.update_agent_run(run_id, status="cancelled")
                    return "已取消", []
                time.sleep(0.02)
        elif self.post_delay:
            time.sleep(self.post_delay)

        db.update_agent_run(run_id, status=self.status, latency_ms=7, tool_calls=2)
        return "报告", self.alerts


@pytest.fixture
def client(tmp_db, monkeypatch):
    # 这些用例测的是作业语义，鉴权由 test_api_auth.py 单独覆盖
    monkeypatch.setattr(config, "API_AUTH_ENABLED", False)
    with TestClient(create_app()) as c:
        yield c


def install(client, **kwargs) -> StubAgent:
    agent = StubAgent(**kwargs)
    client.app.state.runner._agent_factory = lambda: agent
    return agent


def wait_for(client, run_id: str, statuses: set[str], timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    body: dict = {}
    while time.monotonic() < deadline:
        body = client.get(f"/v1/runs/{run_id}").json()
        if body.get("status") in statuses:
            return body
        time.sleep(0.02)
    raise AssertionError(f"run {run_id} 未在 {timeout}s 内进入 {statuses}: {body}")


# --- 提交 -----------------------------------------------------------------

def test_submit_returns_202_with_location_and_queued_state(client):
    install(client, pre_delay=0.3)

    response = client.post("/v1/runs", json={"task": "巡检 A"})

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "queued"
    assert body["source"] == "api"
    assert body["task"] == "巡检 A"
    assert body["metrics"] == {
        "tool_calls": 0, "prompt_tokens": 0,
        "completion_tokens": 0, "latency_ms": 0,
    }
    assert response.headers["location"] == f"/v1/runs/{body['run_id']}"
    assert response.headers["x-request-id"]
    assert body["_links"]["self"] == f"/v1/runs/{body['run_id']}"
    assert body["_links"]["events"].endswith("/events")
    # 子资源端点未落地前不回假链接
    assert body["_links"]["report"] is None
    assert body["_links"]["alerts"] is None

    done = wait_for(client, body["run_id"], {"succeeded"})
    assert done["metrics"]["latency_ms"] == 7
    assert done["started_at"] and done["finished_at"]


def test_submit_with_registered_product_builds_task_from_registry(client, tmp_db):
    register_product(
        "github:facebook/react", "github", "latest_version",
        {"owner": "facebook", "repo": "react"},
    )
    agent = install(client, pre_delay=0.1)

    response = client.post(
        "/v1/runs", json={"product_id": "github:facebook/react"}
    )

    assert response.status_code == 202
    wait_for(client, response.json()["run_id"], {"succeeded"})
    assert agent.tasks and "github:facebook/react" in agent.tasks[0]
    assert "latest_version" in agent.tasks[0]


def test_task_wins_when_both_targets_are_given(client):
    register_product(
        "github:facebook/react", "github", "latest_version",
        {"owner": "facebook", "repo": "react"},
    )
    agent = install(client, pre_delay=0.1)

    response = client.post(
        "/v1/runs",
        json={"product_id": "github:facebook/react", "task": "显式任务优先"},
    )

    assert response.status_code == 202
    wait_for(client, response.json()["run_id"], {"succeeded"})
    assert agent.tasks == ["显式任务优先"]


def test_submit_unknown_product_is_404(client):
    install(client)
    response = client.post("/v1/runs", json={"product_id": "github:ghost/missing"})

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "PRODUCT_NOT_FOUND"
    assert error["details"]["product_id"] == "github:ghost/missing"


def test_submit_without_target_is_400(client):
    response = client.post("/v1/runs", json={})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_ARGUMENT"


def test_unknown_field_is_rejected_instead_of_ignored(client):
    """max_steps 已从契约删除（见 api-spec 5.1），传了必须报错而不是静默忽略。"""
    response = client.post("/v1/runs", json={"task": "x", "max_steps": 12})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_ARGUMENT"


# --- 查询与列表 -----------------------------------------------------------

def test_get_run_returns_404_for_unknown_id(client):
    response = client.get("/v1/runs/run-does-not-exist")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "RUN_NOT_FOUND"


def test_list_filters_by_status_and_product(client):
    install(client, pre_delay=0.05)
    first = client.post("/v1/runs", json={"task": "A", "product_id": "p:a"}).json()
    second = client.post("/v1/runs", json={"task": "B", "product_id": "p:b"}).json()
    wait_for(client, first["run_id"], {"succeeded"})
    wait_for(client, second["run_id"], {"succeeded"})

    all_runs = client.get("/v1/runs").json()
    assert all_runs["count"] == 2

    succeeded = client.get("/v1/runs", params={"status": "succeeded"}).json()
    assert succeeded["count"] == 2

    queued = client.get("/v1/runs", params={"status": "queued"}).json()
    assert queued["count"] == 0

    by_product = client.get("/v1/runs", params={"product_id": "p:a"}).json()
    assert by_product["count"] == 1
    assert by_product["items"][0]["task"] == "A"


def test_list_rejects_unknown_status(client):
    response = client.get("/v1/runs", params={"status": "exploded"})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_ARGUMENT"


# --- 取消 -----------------------------------------------------------------

def test_cancel_terminal_run_is_409(client):
    install(client, pre_delay=0.05)
    run_id = client.post("/v1/runs", json={"task": "A"}).json()["run_id"]
    wait_for(client, run_id, {"succeeded"})

    response = client.post(f"/v1/runs/{run_id}/cancel")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "RUN_NOT_CANCELLABLE"


def test_cancel_unknown_run_is_404(client):
    response = client.post("/v1/runs/nope/cancel")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "RUN_NOT_FOUND"


def test_cancel_running_run_is_cooperative(client):
    install(client, post_delay=2.0, honor_cancel=True)
    run_id = client.post("/v1/runs", json={"task": "长任务"}).json()["run_id"]
    wait_for(client, run_id, {"running"})

    response = client.post(f"/v1/runs/{run_id}/cancel")

    assert response.status_code == 202
    assert response.json()["status"] in {"running", "cancelled"}
    cancelled = wait_for(client, run_id, {"cancelled"})
    assert cancelled["error"] is None


# --- HITL ----------------------------------------------------------------

def test_waiting_hitl_run_exposes_approval_and_can_be_cancelled(client):
    critical = [{
        "alert_id": 42, "product_id": "ecommerce:P1",
        "severity": "critical", "detail": "暴跌", "alert_type": "price_drop",
    }]
    install(client, status="paused", alerts=critical)
    run_id = client.post(
        "/v1/runs", json={"task": "需要审批", "hitl_policy": "web_queue"}
    ).json()["run_id"]

    deadline = time.monotonic() + 5
    body = client.get(f"/v1/runs/{run_id}").json()
    while body.get("approval") is None and time.monotonic() < deadline:
        time.sleep(0.02)
        body = client.get(f"/v1/runs/{run_id}").json()

    assert body["status"] == "waiting_hitl"
    assert body["approval"]["pending_alerts"] == 1
    assert len(body["approval"]["token"]) == 32
    assert body["approval"]["expires_at"]

    cancelled = client.post(f"/v1/runs/{run_id}/cancel")
    assert cancelled.status_code == 202
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["approval"] is None
    # 待决策项被关闭，超时循环不会把它 resume 成 rejected
    assert client.app.state.registry.list_pending() == []


# --- SSE ------------------------------------------------------------------

def test_sse_streams_status_then_done_for_terminal_run(client):
    install(client, pre_delay=0.05)
    run_id = client.post("/v1/runs", json={"task": "SSE"}).json()["run_id"]
    wait_for(client, run_id, {"succeeded"})

    with client.stream("GET", f"/v1/runs/{run_id}/events") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        text = "".join(response.iter_text())

    assert "event: status" in text
    assert '"status": "succeeded"' in text
    assert "event: done" in text
    assert text.rstrip().endswith("}")  # 每条事件都以空行结束


def test_sse_replays_after_last_event_id(client):
    install(client, pre_delay=0.05)
    run_id = client.post("/v1/runs", json={"task": "SSE replay"}).json()["run_id"]
    wait_for(client, run_id, {"succeeded"})

    with client.stream("GET", f"/v1/runs/{run_id}/events") as response:
        first = "".join(response.iter_text())

    # 首帧是 status(id=1)，done 的 id 应是 2
    assert "id: 1\nevent: status" in first
    assert "id: 2\nevent: done" in first

    with client.stream(
        "GET",
        f"/v1/runs/{run_id}/events",
        headers={"Last-Event-ID": "1"},
    ) as response:
        replay = "".join(response.iter_text())

    assert "id: 1" not in replay
    assert "id: 2\nevent: done" in replay
    # 终态已经推过，重连不应再补一条 status
    assert "event: status" not in replay


def test_sse_unknown_run_is_404(client):
    response = client.get("/v1/runs/nope/events")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "RUN_NOT_FOUND"


def test_event_log_keeps_runs_isolated():
    """不同 run 的事件各存各的桶，并发订阅不会串台。"""
    from api.sse import EventLog

    log = EventLog(window=100)
    log.append("run-a", "status", {"status": "queued"})
    log.append("run-b", "status", {"status": "running"})
    log.append("run-a", "done", {"status": "succeeded"})

    assert [e[2]["status"] for e in log.since("run-a", "0")] == [
        "queued", "succeeded",
    ]
    assert [e[2]["status"] for e in log.since("run-b", "0")] == ["running"]


def test_event_log_reports_out_of_window_cursor():
    """游标滑出 100 条窗口时返回 None，调用方改发当前状态。"""
    from api.sse import EventLog

    log = EventLog(window=2)
    for index in range(5):
        log.append("run-a", "status", {"i": index})

    assert log.since("run-a", "0") is None      # 1..3 已被挤出窗口
    assert [e[2]["i"] for e in log.since("run-a", "3")] == [3, 4]
