"""PendingRegistry / TaskRunner 单元测试（无 LLM、无网络）。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from webapp.hitl import PendingRegistry, TaskRunner


class FakeAgent:
    """记录 resume 决策的假 agent。"""

    def __init__(self, pending=None):
        self._pending = pending or []
        self.decisions: list[bool] = []

    def run(self, task: str, product_id: str | None = None):
        return "【检查报告】完成", self._pending

    def resume(self, decision: bool) -> str:
        self.decisions.append(decision)
        return "完成"


def test_registry_add_list_pop(tmp_db):
    reg = PendingRegistry(timeout_minutes=5)
    run = reg.add(FakeAgent(), "task", [{"severity": "critical"}])
    assert len(reg.list_pending()) == 1
    assert reg.list_pending()[0].token == run.token
    assert reg.pop(run.token) is not None
    assert reg.pop(run.token) is None  # 第二次 pop 幂等


def test_registry_expire_overdue_rejects(tmp_db):
    reg = PendingRegistry(timeout_minutes=5)
    agent = FakeAgent()
    reg.add(agent, "task", [])
    past = datetime.now() + timedelta(minutes=10)
    expired = reg.expire_overdue(now=past)
    assert len(expired) == 1
    assert agent.decisions == [False]  # 自动拒绝
    assert reg.list_pending() == []


def test_registry_not_expired_kept(tmp_db):
    reg = PendingRegistry(timeout_minutes=30)
    reg.add(FakeAgent(), "task", [])
    reg.expire_overdue()  # now < deadline
    assert len(reg.list_pending()) == 1


def test_task_runner_registers_pending(tmp_db):
    def factory():
        return FakeAgent(pending=[{"severity": "critical", "detail": "d"}])

    reg = PendingRegistry(timeout_minutes=5)
    runner = TaskRunner(reg, agent_factory=factory)
    fut = runner.submit_check("检查 H1")
    pending = fut.result(timeout=5)
    assert len(pending) == 1
    assert len(reg.list_pending()) == 1
    assert runner.running == 0


def test_task_runner_error_keeps_count_sane(tmp_db):
    from agent.core import AgentError

    def factory():
        raise AgentError("no api key")

    reg = PendingRegistry(timeout_minutes=5)
    runner = TaskRunner(reg, agent_factory=factory)
    fut = runner.submit_check("x")
    with pytest.raises(AgentError):
        fut.result(timeout=5)
    assert runner.running == 0
