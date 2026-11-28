"""``Idempotency-Key``：重放、冲突与并发（api-spec 6.1）。

验收要求：同 key 并发提交 2 次只产生 1 个 run、1 条 ``agent_runs``。
并发用例直接打服务层——TestClient 的并发语义不是这里要测的东西。
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import config
from api.app import create_app
from service import jobstore
from tools.helpers import get_db


class StubAgent:
    def __init__(self) -> None:
        self.thread_id = ""

    def run(self, task, product_id=None, *, run_id=None, thread_id=None,
            source=None, cancel_check=None):
        self.thread_id = thread_id
        db = get_db()
        db.start_agent_run(
            run_id=run_id, thread_id=thread_id, task=task,
            product_id=product_id, source=source or "cli",
        )
        db.update_agent_run(run_id, status="done")
        return "报告", []


@pytest.fixture
def client(tmp_db, monkeypatch):
    monkeypatch.setattr(config, "API_AUTH_ENABLED", False)
    app = create_app()
    app.state.runner._agent_factory = lambda: StubAgent()
    with TestClient(app) as c:
        yield c


def test_same_key_same_body_replays_the_same_run(client, tmp_db):
    headers = {"Idempotency-Key": "order-42"}

    first = client.post("/v1/runs", json={"task": "幂等"}, headers=headers)
    second = client.post("/v1/runs", json={"task": "幂等"}, headers=headers)

    assert first.status_code == 202
    assert second.status_code == 200          # 重放不是新建
    assert first.json()["run_id"] == second.json()["run_id"]
    assert first.headers["location"] == second.headers["location"]
    assert len(jobstore.list_runs(limit=10)) == 1
    assert len(get_db().execute("SELECT * FROM api_idempotency")) == 1


def test_same_key_different_body_is_400(client):
    headers = {"Idempotency-Key": "order-42"}
    client.post("/v1/runs", json={"task": "原始"}, headers=headers)

    response = client.post("/v1/runs", json={"task": "改内容"}, headers=headers)

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "INVALID_ARGUMENT"
    assert error["message"] == "idempotency key reused with different payload"
    assert error["details"]["idempotency_key"] == "order-42"


def test_without_key_each_submit_is_a_new_run(client):
    first = client.post("/v1/runs", json={"task": "无键"})
    second = client.post("/v1/runs", json={"task": "无键"})

    assert first.status_code == second.status_code == 202
    assert first.json()["run_id"] != second.json()["run_id"]


@pytest.mark.parametrize("value", ["", "   ", "k" * 129])
def test_invalid_key_header_is_400(client, value):
    response = client.post(
        "/v1/runs", json={"task": "x"}, headers={"Idempotency-Key": value}
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_ARGUMENT"


def test_expired_key_can_be_reused(client, tmp_db):
    headers = {"Idempotency-Key": "order-42"}
    first = client.post("/v1/runs", json={"task": "原始"}, headers=headers)

    stale = (datetime.now() - timedelta(hours=config.RUN_TTL_HOURS + 1)).isoformat(
        timespec="seconds"
    )
    tmp_db.execute(
        "UPDATE api_idempotency SET created_at = ? WHERE key = ?", (stale, "order-42")
    )

    second = client.post("/v1/runs", json={"task": "新内容"}, headers=headers)

    assert second.status_code == 202
    assert second.json()["run_id"] != first.json()["run_id"]


def test_concurrent_same_key_creates_exactly_one_run(client, tmp_db):
    service = client.app.state.run_service
    barrier = threading.Barrier(4)
    results: list[tuple] = []
    errors: list[Exception] = []
    lock = threading.Lock()

    def worker() -> None:
        barrier.wait(timeout=5)
        try:
            outcome = service.submit_once(
                task="并发提交", idempotency_key="race-key", request_hash="same-hash"
            )
        except Exception as exc:  # noqa: BLE001 — 收集后在主线程断言
            with lock:
                errors.append(exc)
            return
        with lock:
            results.append(outcome)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert errors == []
    assert len(results) == 4
    assert len({record.run_id for record, _ in results}) == 1
    assert sum(1 for _, created in results if created) == 1
    assert len(jobstore.list_runs(limit=10)) == 1
