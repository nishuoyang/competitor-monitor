"""HITL 应用服务：待确认集合（内存 + SQLite 双写）与决策入口。

从 ``webapp/hitl.py`` 迁出，行为不变——``webapp.hitl`` 只保留为兼容导入壳。
放在 ``service/`` 的理由：``/api/*`` 与 ``/v1/*`` 共用同一套审批语义，
审批不能只属于页面层。

- 每次巡检新建独立 Agent 实例（``Agent.resume()`` 绑定实例状态，共享会互踩）。
- pending 同时落 ``hitl_pending`` 表，进程重启后 ``restore_from_db()``
  可用持久化 thread_id 从 checkpoint 恢复，不再「重启即丢」。
- 每条 approve/reject 写 ``alert_decisions``（审批人 / 时间 / 原因），
  超时自动拒绝同样留痕。
- 告警判定按**告警粒度**：拒掉一条 critical 不会连坐同批 warning。
"""

from __future__ import annotations

import logging
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

import config

logger = logging.getLogger(__name__)


@dataclass
class PendingRun:
    """一次中断在 HITL 门的巡检运行。"""

    token: str
    agent: Any | None        # 内存中的 Agent；进程重启恢复的项为 None
    task: str
    alerts: list[dict[str, Any]]
    created_at: datetime
    deadline: datetime
    product_id: str | None = None
    thread_id: str = ""      # LangGraph checkpoint key，跨进程恢复的凭据
    restored: bool = False


def pending_approval_for_thread(thread_id: str) -> dict[str, Any] | None:
    """按 checkpoint thread 找回仍待决策的审批行（用于 run 资源上的 approval）。"""
    from tools.helpers import get_db

    if not thread_id:
        return None
    for row in get_db().list_pending_runs():
        if row["thread_id"] == thread_id:
            return row
    return None


class PendingRegistry:
    """线程安全的待确认 HITL 集合（内存 + SQLite 双写）。"""

    def __init__(
        self,
        timeout_minutes: int | None = None,
        agent_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._timeout = timedelta(minutes=timeout_minutes or config.HITL_TIMEOUT_MINUTES)
        self._agent_factory = agent_factory
        self._pending: dict[str, PendingRun] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()

    @property
    def timeout_minutes(self) -> int:
        return int(self._timeout.total_seconds() // 60)

    @staticmethod
    def _db():
        from tools.helpers import get_db

        return get_db()

    def add(
        self,
        agent: Any,
        task: str,
        alerts: list[dict[str, Any]],
        product_id: str | None = None,
        *,
        thread_id: str | None = None,
        persist: bool = True,
    ) -> PendingRun:
        from agent.core import Agent

        now = datetime.now()
        # P1-3: a real Agent carries its own per-run thread_id. Fall back to
        # the legacy message hash only for minimal test doubles.
        resolved_thread = (
            thread_id
            or getattr(agent, "thread_id", None)
            or Agent._thread_id(task)
        )
        run = PendingRun(
            token=uuid.uuid4().hex,
            agent=agent,
            task=task,
            alerts=alerts,
            created_at=now,
            deadline=now + self._timeout,
            product_id=product_id,
            thread_id=resolved_thread,
        )
        with self._lock:
            self._pending[run.token] = run
        if persist:
            self._db().insert_pending_run(
                token=run.token,
                task=run.task,
                thread_id=run.thread_id,
                product_id=run.product_id,
                alerts=run.alerts,
                created_at=run.created_at.isoformat(timespec="seconds"),
                deadline=run.deadline.isoformat(timespec="seconds"),
            )
        return run

    def pop(self, token: str) -> PendingRun | None:
        with self._lock:
            return self._pending.pop(token, None)

    def get(self, token: str) -> PendingRun | None:
        with self._lock:
            return self._pending.get(token)

    def list_pending(self) -> list[PendingRun]:
        with self._lock:
            return sorted(self._pending.values(), key=lambda r: r.created_at)

    def restore_from_db(self) -> list[PendingRun]:
        """Rebuild pending runs from DB after a Web process restart.

        The original Agent object is gone, so ``agent`` stays None; decide()
        creates a fresh Agent and resumes by the persisted ``thread_id``.
        """
        restored: list[PendingRun] = []
        for row in self._db().list_pending_runs():
            with self._lock:
                if row["token"] in self._pending:
                    continue
                run = PendingRun(
                    token=row["token"],
                    agent=None,
                    task=row["task"],
                    alerts=row["alerts"],
                    created_at=datetime.fromisoformat(row["created_at"]),
                    deadline=datetime.fromisoformat(row["deadline"]),
                    product_id=row["product_id"],
                    thread_id=row["thread_id"],
                    restored=True,
                )
                self._pending[run.token] = run
                restored.append(run)
        if restored:
            logger.info("Restored %d pending HITL run(s) from DB", len(restored))
        return restored

    def agent_for(self, run: PendingRun):
        if run.agent is not None:
            return run.agent
        factory = self._agent_factory
        if factory is None:
            from agent.core import Agent

            factory = Agent
        return factory()

    def _resume(self, run: PendingRun, payload: Any) -> str:
        """Resume in-process runs with the legacy signature; restored runs
        need an explicit thread_id + task because the Agent is brand new."""
        if run.agent is not None:
            if getattr(run.agent, "thread_id", None):
                return run.agent.resume(
                    payload, thread_id=run.thread_id, task=run.task
                )
            return run.agent.resume(payload)
        agent = self.agent_for(run)
        return agent.resume(payload, thread_id=run.thread_id, task=run.task)

    @staticmethod
    def _record_decisions(
        run: PendingRun,
        decision: str,
        decided_by: str,
        reason: str | None,
        overrides: dict[str, str] | None = None,
    ) -> None:
        db = PendingRegistry._db()
        for alert in run.alerts:
            aid = alert.get("alert_id")
            verdict = (overrides or {}).get(str(aid), decision)
            db.insert_alert_decision(
                token=run.token,
                alert_id=aid,
                product_id=alert.get("product_id") or run.product_id,
                severity=alert.get("severity"),
                decision=verdict,
                decided_by=decided_by,
                reason=reason,
            )

    def decide(
        self,
        token: str,
        decision: str,
        *,
        alert_decisions: dict[str, str] | None = None,
        decided_by: str = "web",
        reason: str | None = None,
    ) -> dict[str, Any] | None:
        """Resolve one pending run: audit first, then resume the graph.

        Auditing happens before resume so a resume failure still leaves a
        record of what the human decided.
        """
        run = self.pop(token)
        if run is None:
            return None
        overrides = {
            str(k): ("approve" if str(v) == "approve" else "reject")
            for k, v in (alert_decisions or {}).items()
        }
        self._record_decisions(run, decision, decided_by, reason, overrides)
        payload: Any = (
            {"decision": decision, "alert_decisions": overrides}
            if overrides
            else decision == "approve"
        )
        final_answer = self._resume(run, payload)
        self._db().resolve_pending_run(
            token, "approved" if decision == "approve" else "rejected"
        )
        return {"final_answer": final_answer, "restored": run.restored}

    def discard(
        self,
        token: str,
        *,
        decided_by: str = "api",
        reason: str | None = None,
    ) -> PendingRun | None:
        """Drop a pending run without resuming the graph (used by cancel).

        Cancel is terminal: the suspended checkpoint is abandoned rather than
        resumed, so nothing is notified and no report is produced. The
        decision is still audited and the DB row is closed as ``rejected``.
        """
        run = self.pop(token)
        if run is None:
            return None
        self._record_decisions(run, "reject", decided_by, reason)
        self._db().resolve_pending_run(token, "rejected")
        return run

    def expire_overdue(self, now: datetime | None = None) -> list[PendingRun]:
        """对超时 pending 自动拒绝（resume(False)）并移除，返回被处理列表。"""
        now = now or datetime.now()
        with self._lock:
            expired = [r for r in self._pending.values() if r.deadline < now]
            for r in expired:
                del self._pending[r.token]
        for r in expired:
            logger.info("HITL timeout: rejecting %s (%s)", r.token, r.task[:60])
            self._record_decisions(r, "reject", "timeout", "超时自动拒绝")
            self._db().resolve_pending_run(r.token, "expired")
            try:
                self._resume(r, False)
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
