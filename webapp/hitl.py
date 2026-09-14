"""HITL 桥接：线程池执行巡检任务，critical 中断登记到 PendingRegistry 供 Web 确认。

- 每次巡检新建独立 Agent 实例：Agent.resume() 绑定实例的 _last_message，
  多个 run 共享同一实例会互相覆盖 thread_id。
- 进程重启后 registry 丢失：重启前的 pending 无法续批（等效拒绝），
  agent 侧的 eval_runs 已完成记录。
"""

from __future__ import annotations

import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

import config

logger = logging.getLogger(__name__)


@dataclass
class PendingRun:
    """一次中断在 HITL 门的巡检运行。"""

    token: str
    agent: Any            # Agent 实例（已 run() 暂停在 confirm 节点）
    task: str             # 任务消息（thread_id 由其哈希决定）
    alerts: list[dict[str, Any]]
    created_at: datetime
    deadline: datetime
    product_id: str | None = None


class PendingRegistry:
    """线程安全的待确认 HITL 集合（内存态）。"""

    def __init__(self, timeout_minutes: int | None = None) -> None:
        self._timeout = timedelta(minutes=timeout_minutes or config.HITL_TIMEOUT_MINUTES)
        self._pending: dict[str, PendingRun] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def add(
        self,
        agent: Any,
        task: str,
        alerts: list[dict[str, Any]],
        product_id: str | None = None,
    ) -> PendingRun:
        now = datetime.now()
        run = PendingRun(
            token=uuid.uuid4().hex,
            agent=agent,
            task=task,
            alerts=alerts,
            created_at=now,
            deadline=now + self._timeout,
            product_id=product_id,
        )
        with self._lock:
            self._pending[run.token] = run
        return run

    def pop(self, token: str) -> PendingRun | None:
        with self._lock:
            return self._pending.pop(token, None)

    def list_pending(self) -> list[PendingRun]:
        with self._lock:
            return sorted(self._pending.values(), key=lambda r: r.created_at)

    def expire_overdue(self, now: datetime | None = None) -> list[PendingRun]:
        """对超时 pending 自动拒绝（resume(False)）并移除，返回被处理列表。"""
        now = now or datetime.now()
        with self._lock:
            expired = [r for r in self._pending.values() if r.deadline < now]
            for r in expired:
                del self._pending[r.token]
        for r in expired:
            logger.info("HITL timeout: rejecting %s (%s)", r.token, r.task[:60])
            try:
                r.agent.resume(False)
            except Exception as e:  # noqa: BLE001 — 记录并保持循环存活
                logger.error("HITL timeout resume failed for %s: %s", r.token, e)
        return expired

    def start_timeout_loop(self, interval_seconds: float = 30.0) -> None:
        """启动 daemon 轮询线程，定期拒绝过期 pending。"""

        def _loop() -> None:
            while not self._stop.is_set():
                self._stop.wait(interval_seconds)
                self.expire_overdue()

        t = threading.Thread(target=_loop, name="hitl-timeout", daemon=True)
        t.start()

    def stop_timeout_loop(self) -> None:
        self._stop.set()


class TaskRunner:
    """巡检执行器：任务提交到线程池，critical 中断登记 registry。"""

    def __init__(
        self,
        registry: PendingRegistry,
        agent_factory: Callable[[], Any] | None = None,
        max_workers: int = 4,
    ) -> None:
        from agent.core import Agent

        self.registry = registry
        self._agent_factory = agent_factory or Agent
        self._executor = ThreadPoolExecutor(max_workers=max_workers)
        self._running = 0
        self._lock = threading.Lock()

    @property
    def running(self) -> int:
        """已提交未完成的巡检数。"""
        with self._lock:
            return self._running

    def submit_check(self, task: str, product_id: str | None = None):
        """异步提交一次巡检任务，返回 concurrent.futures.Future。"""
        with self._lock:
            self._running += 1
        future = self._executor.submit(self._run_once, task, product_id)
        future.add_done_callback(lambda f: self._finish(future))
        return future

    def _finish(self, future: Any) -> None:
        with self._lock:
            self._running -= 1
        try:
            future.result()
        except Exception as e:  # noqa: BLE001
            logger.error("Check task failed: %s", e)

    def _run_once(
        self, task: str, product_id: str | None = None
    ) -> list[dict[str, Any]]:
        agent = self._agent_factory()
        _answer, pending = agent.run(task, product_id=product_id)
        if pending:
            self.registry.add(agent, task, pending, product_id=product_id)
        return pending
