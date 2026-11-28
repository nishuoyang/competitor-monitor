"""service/run_service.py：提交解析、取消语义、队列背压与重启重排。"""

from __future__ import annotations

import time

import pytest

import config
from service import jobstore
from service.approval_service import PendingRegistry
from service.jobstore import RunStatus
from service.run_service import (
    ProductNotFound,
    QueueFull,
    RunNotCancellable,
    RunNotFound,
    RunService,
    TaskRunner,
)
from tools.helpers import get_db
from tools.registry import register_product
from tools.run_context import new_run_id, thread_id_for


class StubAgent:
    def __init__(self, status: str = "done") -> None:
        self.status = status
        self.thread_id = ""
        self.source = "cli"

    def run(self, task, product_id=None, *, run_id=None, thread_id=None,
            source=None, cancel_check=None):
        self.thread_id = thread_id
        get_db().start_agent_run(
            run_id=run_id, thread_id=thread_id, task=task,
            product_id=product_id, source=source or "cli",
        )
        get_db().update_agent_run(run_id, status=self.status)
        return "报告", []


@pytest.fixture
def service(tmp_db):
    registry = PendingRegistry(timeout_minutes=5)
    runner = TaskRunner(registry, agent_factory=lambda: StubAgent())
    yield RunService(runner, registry)
    runner.shutdown()


def test_submit_with_product_only_uses_registry_task(service, tmp_db):
    register_product(
        "github:facebook/react", "github", "latest_version",
        {"owner": "facebook", "repo": "react"},
    )

    record = service.submit(product_id="github:facebook/react")

    assert record.source == "api"
    assert record.product_id == "github:facebook/react"
    assert "github:facebook/react" in record.task
    assert "latest_version" in record.task


def test_submit_unknown_product_raises(service):
    with pytest.raises(ProductNotFound) as exc:
        service.submit(product_id="github:ghost/missing")
    assert exc.value.product_id == "github:ghost/missing"


def test_submit_rejects_when_queue_is_full(tmp_db):
    registry = PendingRegistry(timeout_minutes=5)
    runner = TaskRunner(
        registry, agent_factory=lambda: StubAgent(), queue_capacity=0
    )
    service = RunService(runner, registry)
    try:
        with pytest.raises(QueueFull):
            service.submit(task="满了")
        # 容量不足时不应留下排队记录
        assert jobstore.list_runs(limit=10) == []
    finally:
        runner.shutdown()


def test_get_and_cancel_unknown_run(service):
    with pytest.raises(RunNotFound):
        service.get("run-missing")
    with pytest.raises(RunNotFound):
        service.cancel("run-missing")


def test_cancel_terminal_run_raises(service, tmp_db):
    run_id = service.submit(task="很快完成").run_id
    deadline = time.monotonic() + 5
    while jobstore.get_run(run_id)["status"] != "done":
        assert time.monotonic() < deadline
        time.sleep(0.02)

    with pytest.raises(RunNotCancellable):
        service.cancel(run_id)


def test_worker_skips_agent_when_cancel_requested(tmp_db):
    """排队期间被取消的 run 不应产生任何副作用（agent 压根没被创建）。"""
    run_id = new_run_id()
    thread = thread_id_for(run_id)
    jobstore.create_run(
        run_id=run_id, thread_id=thread, task="排队中",
        product_id=None, source="api",
    )
    jobstore.request_cancel(run_id)

    created: list[int] = []

    def factory():
        created.append(1)
        return StubAgent()

    runner = TaskRunner(
        PendingRegistry(timeout_minutes=5), agent_factory=factory
    )
    try:
        pending = runner._run_once("排队中", None, "web_queue", run_id, thread, "api")
    finally:
        runner.shutdown()

    assert pending == []
    assert created == []
    assert jobstore.get_run(run_id)["status"] == "cancelled"


def test_recover_orphans_requeues_created_runs(tmp_db):
    run_id = new_run_id()
    thread = thread_id_for(run_id)
    jobstore.create_run(
        run_id=run_id, thread_id=thread, task="重启前的排队作业",
        product_id=None, source="api",
    )
    registry = PendingRegistry(timeout_minutes=5)
    runner = TaskRunner(registry, agent_factory=lambda: StubAgent())
    service = RunService(runner, registry)
    try:
        assert service.recover_orphans() == 1
        deadline = time.monotonic() + 5
        while jobstore.get_run(run_id)["status"] != "done":
            assert time.monotonic() < deadline
            time.sleep(0.02)
    finally:
        runner.shutdown()


def test_list_status_filter_maps_succeeded_to_all_success_states(service, tmp_db):
    """succeeded 必须覆盖 done / approved / rejected，否则过滤会漏 run。"""
    for index, internal in enumerate(("done", "approved", "rejected", "failed")):
        run_id = new_run_id()
        jobstore.create_run(
            run_id=run_id, thread_id=thread_id_for(run_id), task=f"t{index}",
            product_id=None, source="api",
        )
        tmp_db.update_agent_run(run_id, status=internal)

    succeeded = service.list(status="succeeded")
    failed = service.list(status="failed")
    assert {r.internal_status for r in succeeded} == {"done", "approved", "rejected"}
    assert [r.internal_status for r in failed] == ["failed"]


def test_list_respects_limit(service, tmp_db):
    for index in range(3):
        run_id = new_run_id()
        jobstore.create_run(
            run_id=run_id, thread_id=thread_id_for(run_id), task=f"t{index}",
            product_id=None, source="api",
        )
        tmp_db.update_agent_run(run_id, status="done")

    assert len(service.list(limit=2)) == 2
    assert service.list(status=RunStatus.QUEUED) == []


def test_delete_run_only_removes_queued_rows(tmp_db):
    queued = new_run_id()
    jobstore.create_run(
        run_id=queued, thread_id=thread_id_for(queued), task="queued",
        product_id=None, source="api",
    )
    jobstore.delete_run(queued)
    assert jobstore.get_run(queued) is None

    started = new_run_id()
    jobstore.create_run(
        run_id=started, thread_id=thread_id_for(started), task="started",
        product_id=None, source="api",
    )
    tmp_db.update_agent_run(started, status="running")
    jobstore.delete_run(started)          # running 不允许被删
    assert jobstore.get_run(started) is not None


def test_submit_defaults_to_web_queue_not_the_scheduler_policy(
    service, tmp_db, monkeypatch
):
    """``/v1`` 的默认策略是 web_queue。

    不能复用 ``SCHEDULE_HITL_POLICY``：那是无人值守调度器的策略（默认
    auto_approve），对外接口默认自动批准等于把 HITL 关掉。
    """
    seen: list[str] = []
    monkeypatch.setattr(config, "SCHEDULE_HITL_POLICY", "auto_approve")

    original = service.runner.submit_run

    def spy(**kwargs):
        seen.append(kwargs["hitl_policy"])
        return original(**kwargs)

    monkeypatch.setattr(service.runner, "submit_run", spy)
    service.submit(task="策略检查")
    assert seen == ["web_queue"]
