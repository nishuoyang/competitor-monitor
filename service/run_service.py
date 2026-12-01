"""Run 用例：提交、查询、列表、取消（包 TaskRunner）。

``api/`` 只调用这一层；``webapp/`` 通过 ``webapp.hitl`` 的兼容壳使用同一个
``TaskRunner``，行为与迁移前一致。

取消是**协作式**的（api-spec 第 8 节）：Python 线程无法安全中断，所以
``POST /cancel`` 只置 ``cancel_requested_at`` 并返回 202，由 agent 在下一个
工具调用边界自己停下。排队态没有副作用，可以直接落 ``cancelled``。
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable

from service import jobstore
from service.approval_service import PendingRegistry, pending_approval_for_thread
from service.jobstore import RunRecord, RunSource, RunStatus
from service.product_service import ProductNotFound, ProductService
from tools.helpers import get_db
from tools.run_context import new_run_id, thread_id_for

logger = logging.getLogger(__name__)

#: 无状态的产品查询入口（每次调用都走进程内 DB 单例）。
_PRODUCTS = ProductService()

#: ``/v1`` 提交的作业默认 HITL 策略。
#:
#: 刻意**不**复用 ``SCHEDULE_HITL_POLICY``：那是给无人值守的调度器准备的
#: （默认 auto_approve）。对外接口如果也默认自动批准，critical 告警会在没有
#: 任何人工确认的情况下直接推送——等于把 HITL 关掉。偏离理由见 api-spec 5.1。
API_DEFAULT_HITL_POLICY = "web_queue"

__all__ = [
    "IdempotencyConflict",
    "ProductNotFound",
    "QueueFull",
    "RunApprovalView",
    "RunNotFound",
    "RunNotCancellable",
    "RunService",
    "RunServiceError",
    "TaskRunner",
]


class RunServiceError(Exception):
    """服务层错误基类；由路由层翻译成 ApiError 与 HTTP 状态码。"""


class RunNotFound(RunServiceError):
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        super().__init__(f"run 不存在: {run_id}")


class RunNotCancellable(RunServiceError):
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        super().__init__(f"run 已是终态，不能取消: {run_id}")


class QueueFull(RunServiceError):
    def __init__(self, capacity: int) -> None:
        self.capacity = capacity
        super().__init__(f"线程池已满（容量 {capacity}），请稍后重试")


class IdempotencyConflict(RunServiceError):
    """同一个 Idempotency-Key 配了不同的请求体。"""

    def __init__(self, key: str) -> None:
        self.key = key
        super().__init__("idempotency key reused with different payload")


@dataclass(frozen=True)
class RunApprovalView:
    """run 资源上携带的审批摘要。"""

    token: str
    expires_at: str
    pending_alerts: int


class TaskRunner:
    """巡检执行器：任务提交到有界线程池，critical 中断登记 registry。"""

    def __init__(
        self,
        registry: PendingRegistry,
        agent_factory: Callable[[], Any] | None = None,
        max_workers: int | None = None,
        source: str = "web",
        queue_capacity: int | None = None,
    ) -> None:
        from agent.core import Agent

        import config

        self.registry = registry
        self._agent_factory = agent_factory or Agent
        # 并发上限来自 config：本地单卡模型默认 1（并发只会排队并撞超时），
        # 云端 API 默认 4。显式传参仍然优先，测试可注入。
        if max_workers is None:
            max_workers = config.CHECK_MAX_WORKERS
        self._executor = ThreadPoolExecutor(max_workers=max_workers)
        self._running = 0
        self._lock = threading.Lock()
        # 有界队列：满了就 429 QUEUE_FULL，而不是无限堆任务把内存吃光。
        # 下限 8 是为了串行模式（max_workers=1）：否则一次「立即巡检全部」
        # 提交超过 2 个产品就会被容量挡住。
        self._capacity = (
            queue_capacity if queue_capacity is not None
            else max(8, max_workers * 2)
        )
        # 旧 submit_check 路径的入口来源（CLI / Web 兼容路径）。
        self.source = source

    @property
    def running(self) -> int:
        """已提交未完成的巡检数。"""
        with self._lock:
            return self._running

    @property
    def capacity(self) -> int:
        return self._capacity

    def has_capacity(self) -> bool:
        with self._lock:
            return self._running < self._capacity

    def shutdown(self) -> None:
        """停止接收新任务；已在跑的任务各自跑完（不阻塞退出）。"""
        self._executor.shutdown(wait=False)

    def submit_check(
        self,
        task: str,
        product_id: str | None = None,
        hitl_policy: str = "web_queue",
    ):
        """异步提交一次巡检任务，返回 concurrent.futures.Future。

        这是 Web 管理台与 Web 调度器使用的旧入口：agent 自己生成 run_id 并
        写 ``agent_runs``。签名保持不变，最小 Agent stub 仍可注入。

        P2-3: ``hitl_policy`` is supplied by the scheduler so CLI and Web
        agree on critical-alert handling. Manual UI checks keep the default
        ``web_queue`` (human confirmation).
        """
        return self._enqueue(self._run_once, task, product_id, hitl_policy)

    def submit_run(
        self,
        *,
        run_id: str,
        thread_id: str,
        task: str,
        product_id: str | None,
        hitl_policy: str,
    ):
        """提交一条已预创建 run 行的作业（``/v1/runs`` 使用）。

        与 ``submit_check`` 的区别：run 身份由服务层给定，状态从 created 起步，
        并且注入协作式取消回调。
        """
        if not self.has_capacity():
            raise QueueFull(self._capacity)
        return self._enqueue(
            self._run_once, task, product_id, hitl_policy,
            run_id, thread_id, RunSource.API.value,
        )

    def _enqueue(self, fn: Callable[..., Any], *args: Any):
        with self._lock:
            self._running += 1
        future = self._executor.submit(fn, *args)
        future.add_done_callback(self._finish)
        return future

    def _finish(self, future: Any) -> None:
        with self._lock:
            self._running -= 1
        try:
            future.result()
        except Exception as e:  # noqa: BLE001
            logger.error("Check task failed: %s", e)

    def _run_once(
        self,
        task: str,
        product_id: str | None = None,
        hitl_policy: str = "web_queue",
        run_id: str | None = None,
        thread_id: str | None = None,
        source: str | None = None,
    ) -> list[dict[str, Any]]:
        if run_id and jobstore.is_cancel_requested(run_id):
            # 排队期间已被取消：不启动 agent，避免任何副作用。
            jobstore.mark_cancelled(run_id)
            return []

        agent = self._agent_factory()
        # 旧签名不传 source：用实例属性注入，最小 Agent stub 会忽略它。
        agent.source = source or self.source
        if run_id:
            try:
                _answer, pending = agent.run(
                    task,
                    product_id=product_id,
                    run_id=run_id,
                    thread_id=thread_id,
                    source=source or self.source,
                    cancel_check=lambda: jobstore.is_cancel_requested(run_id),
                )
            except Exception as exc:  # noqa: BLE001 — 失败也要可查，不能停在 queued
                jobstore.mark_failed(run_id, str(exc)[:500])
                raise
        else:
            # 保持旧调用形状：测试里的 stub 只接受 (task, product_id)。
            _answer, pending = agent.run(task, product_id=product_id)

        if pending:
            if hitl_policy == "auto_approve":
                agent.resume(True)
            elif hitl_policy == "auto_reject":
                agent.resume(False)
            else:
                self.registry.add(agent, task, pending, product_id=product_id)
        return pending


class RunService:
    """run 资源的应用服务：提交、查询、列表、取消。"""

    def __init__(self, runner: TaskRunner, registry: PendingRegistry) -> None:
        self.runner = runner
        self.registry = registry

    # --- 提交 -------------------------------------------------------------

    def submit(
        self,
        *,
        product_id: str | None = None,
        task: str | None = None,
        hitl_policy: str | None = None,
    ) -> RunRecord:
        record, _created = self.submit_once(
            product_id=product_id, task=task, hitl_policy=hitl_policy
        )
        return record

    def submit_once(
        self,
        *,
        product_id: str | None = None,
        task: str | None = None,
        hitl_policy: str | None = None,
        idempotency_key: str | None = None,
        request_hash: str | None = None,
        _heal: bool = True,
    ) -> tuple[RunRecord, bool]:
        """提交一次巡检，返回 ``(record, created)``。

        ``created=False`` 表示命中了幂等键：返回的是先到者的 run，调用方应回
        200 而不是 202。并发同 key 由 ``api_idempotency`` 的 UNIQUE + 条件
        UPSERT 裁决，不用进程内锁（多 worker 下会失效）。
        """
        if not self.runner.has_capacity():
            raise QueueFull(self.runner.capacity)

        resolved_task, resolved_pid = self._resolve_target(product_id, task)
        run_id = new_run_id()
        thread_id = thread_id_for(run_id)

        if idempotency_key:
            jobstore.purge_expired_idempotency()
            claimed, created = jobstore.record_idempotency(
                idempotency_key, run_id, request_hash or ""
            )
            if not created:
                if claimed.request_hash != (request_hash or ""):
                    raise IdempotencyConflict(idempotency_key)
                existing = self._wait_for_run(claimed.run_id)
                if existing is not None:
                    return existing, False
                if _heal:
                    # 先到者在 claim 之后、落行之前失败：键指向不存在的 run。
                    # 丢掉这个键重来一次，避免 24h 内所有重试都拿到空 run。
                    jobstore.forget_idempotency(idempotency_key)
                    return self.submit_once(
                        product_id=product_id, task=task, hitl_policy=hitl_policy,
                        idempotency_key=idempotency_key,
                        request_hash=request_hash, _heal=False,
                    )
                raise RunNotFound(claimed.run_id)

        jobstore.create_run(
            run_id=run_id,
            thread_id=thread_id,
            task=resolved_task,
            product_id=resolved_pid,
            source=RunSource.API,
        )
        try:
            self.runner.submit_run(
                run_id=run_id,
                thread_id=thread_id,
                task=resolved_task,
                product_id=resolved_pid,
                hitl_policy=hitl_policy or API_DEFAULT_HITL_POLICY,
            )
        except QueueFull:
            # 只在 created 态删除，保证不会误删已经开始执行的作业
            jobstore.delete_run(run_id)
            if idempotency_key:
                jobstore.forget_idempotency(idempotency_key)
            raise
        except Exception:
            if idempotency_key:
                jobstore.forget_idempotency(idempotency_key)
            jobstore.mark_failed(run_id, "提交到执行器失败")
            raise
        return self.get(run_id), True

    @staticmethod
    def _wait_for_run(run_id: str, timeout: float = 2.0) -> RunRecord | None:
        """等先到者把 run 行落库；并发同 key 时输家可能早于赢家读到。"""
        deadline = time.monotonic() + timeout
        while True:
            row = jobstore.get_run(run_id)
            if row is not None:
                return jobstore.to_run_record(row)
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.02)

    @staticmethod
    def _resolve_target(
        product_id: str | None, task: str | None
    ) -> tuple[str, str | None]:
        """规格 5.1：两者都给时以 task 为准；只给 product_id 时按注册表拼任务。"""
        if task:
            return task, product_id
        if not product_id:
            # schema 已拦住；这里是防御性兜底
            raise ValueError("product_id 与 task 至少提供一个")
        product = _PRODUCTS.require(product_id)
        return _PRODUCTS.check_task(product), product["product_id"]

    # --- 查询 -------------------------------------------------------------

    def get(self, run_id: str) -> RunRecord:
        row = jobstore.get_run(run_id)
        if row is None:
            raise RunNotFound(run_id)
        return jobstore.to_run_record(row)

    def list(
        self,
        *,
        status: RunStatus | str | None = None,
        product_id: str | None = None,
        limit: int = 20,
    ) -> list[RunRecord]:
        return [
            jobstore.to_run_record(row)
            for row in jobstore.list_runs(
                status=status, product_id=product_id, limit=limit
            )
        ]

    # --- 管理台（/api/*）需要的视图与入口 ---------------------------------

    @property
    def running(self) -> int:
        return self.runner.running

    def list_rows(self, limit: int = 20) -> list[dict[str, Any]]:
        """``/api/runs`` 用：保留内部状态原样，不做对外映射。"""
        return jobstore.list_runs(limit=limit)

    def recent_eval_runs(
        self, *, days: int = 7, limit: int = 10
    ) -> list[dict[str, Any]]:
        return get_db().recent_eval_runs(days=days, limit=limit)

    def submit_console_check(self, product: dict[str, Any]):
        """管理台的「立即巡检」：沿用旧语义，由 agent 自己创建 run 行。"""
        return self.runner.submit_check(
            _PRODUCTS.check_task(product), product_id=product["product_id"]
        )

    def approval_for(self, record: RunRecord) -> RunApprovalView | None:
        if record.status is not RunStatus.WAITING_HITL:
            return None
        row = jobstore.get_run(record.run_id)
        if row is None:
            return None
        pending = pending_approval_for_thread(row["thread_id"])
        if pending is None:
            return None
        return RunApprovalView(
            token=pending["token"],
            expires_at=pending["deadline"],
            pending_alerts=len(pending.get("alerts") or []),
        )

    # --- 取消 -------------------------------------------------------------

    def cancel(self, run_id: str) -> RunRecord:
        row = jobstore.get_run(run_id)
        if row is None:
            raise RunNotFound(run_id)
        if not jobstore.is_cancellable(jobstore.to_public_status(row["status"])):
            raise RunNotCancellable(run_id)
        internal_after = jobstore.request_cancel(run_id)
        if internal_after is None:
            raise RunNotCancellable(run_id)

        if row["status"] == "paused":
            # 挂起中的 run：不 resume（取消就是不再继续），但要把待决策项关掉，
            # 否则超时循环会把它 resume 成 rejected，覆盖 cancelled 终态。
            pending = pending_approval_for_thread(row["thread_id"])
            if pending is not None:
                self.registry.discard(
                    pending["token"],
                    decided_by="api",
                    reason="run cancelled via API",
                )
            jobstore.mark_cancelled(run_id)
        # running：只置标记，等 agent 在下一个工具调用边界自行停下
        return self.get(run_id)

    # --- 重启恢复 ---------------------------------------------------------

    def recover_orphans(self) -> int:
        """把重启前仍排队的 run 重新入队。

        ``created`` 意味着 agent 从未启动（没有任何副作用），所以重排是安全的。
        并发/多实例部署不在本阶段语义内（单机单实例）。
        """
        recovered = 0
        for row in jobstore.list_created_runs():
            try:
                self.runner.submit_run(
                    run_id=row["run_id"],
                    thread_id=row["thread_id"],
                    task=row["task"],
                    product_id=row["product_id"],
                    hitl_policy=API_DEFAULT_HITL_POLICY,
                )
                recovered += 1
            except QueueFull:
                break
            except Exception as exc:  # noqa: BLE001 — 恢复失败不能拖垮启动
                logger.warning("orphan recovery failed for %s: %s", row["run_id"], exc)
                jobstore.mark_failed(row["run_id"], f"重启恢复失败: {exc}")
        if recovered:
            logger.info("Re-enqueued %d queued run(s) after restart", recovered)
        return recovered
