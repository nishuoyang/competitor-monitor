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


# --- 对外审批用例（/v1/approvals） -----------------------------------------

class ApprovalNotFound(Exception):
    def __init__(self, token: str, message: str | None = None) -> None:
        self.token = token
        super().__init__(message or f"审批项不存在: {token}")


class ApprovalAlreadyDecided(Exception):
    def __init__(self, token: str) -> None:
        self.token = token
        super().__init__(f"审批项已决策: {token}")


class ApprovalExpired(Exception):
    def __init__(self, token: str) -> None:
        self.token = token
        super().__init__(f"审批项已过期: {token}")


@dataclass(frozen=True)
class ApprovalView:
    """一条待决策项的只读视图（对外契约的 service 侧形态）。"""

    token: str
    task: str
    product_id: str | None
    status: str
    created_at: str
    expires_at: str
    seconds_remaining: int
    timeout_minutes: int
    timeout_consequence: str
    restored: bool
    alerts: list[dict[str, Any]]
    impact: dict[str, Any]
    thread_id: str = ""


def _impact(alerts: list[dict[str, Any]]) -> dict[str, Any]:
    products = sorted(
        {str(a.get("product_id")) for a in alerts if a.get("product_id")}
    )
    return {
        "critical_count": sum(
            1 for a in alerts if a.get("severity") == "critical"
        ),
        "total_count": len(alerts),
        "products": products,
    }


def _pending_row(token: str) -> dict[str, Any] | None:
    from tools.helpers import get_db

    rows = get_db().execute(
        "SELECT * FROM hitl_pending WHERE token = ?", (token,)
    )
    return rows[0] if rows else None


class ApprovalService:
    """审批用例：列表、详情、决策。

    只认**本进程** registry 里的待决策项。``hitl_pending`` 里状态仍是 pending
    但内存里没有的项，说明它由另一个进程持有（Web 管理台与 API 是两个进程），
    这里不抢着 resume ——否则两边同时 resume 同一个 checkpoint。这类 token
    按“不在本进程”处理，由持有方继续负责。
    """

    def __init__(self, registry: PendingRegistry) -> None:
        self.registry = registry

    def list_pending(self) -> list[ApprovalView]:
        return [self._view(run) for run in self.registry.list_pending()]

    def get(self, token: str) -> ApprovalView:
        run = self.registry.get(token)
        if run is None:
            self._raise_for_missing(token)
        return self._view(run)

    def decide(
        self,
        token: str,
        decision: str,
        *,
        alert_ids: list[int] | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """提交决策。

        ``alert_ids`` 省略（或空）表示整批；给了则只对这些告警生效，其余按
        approve 放行——这就是「拒 critical 不连坐同批 warning」的表达方式。
        """
        run = self.registry.get(token)
        if run is None:
            self._raise_for_missing(token)

        ids = [int(i) for i in (alert_ids or [])]
        if ids:
            batch = "approve"
            overrides = {str(i): decision for i in ids}
        else:
            batch = decision
            overrides = None

        resolved = self.registry.decide(
            token,
            batch,
            alert_decisions=overrides,
            decided_by="api",
            reason=reason,
        )
        if resolved is None:
            # 并发：另一个请求已经把它 pop 走了
            raise ApprovalAlreadyDecided(token)

        from service import jobstore

        row = jobstore.find_run_by_thread(run.thread_id)
        return {
            "token": token,
            "decision": decision,
            "status": "approved" if decision == "approve" else "rejected",
            "run_id": row["run_id"] if row else None,
            "run_status": (
                jobstore.to_public_status(row["status"]) if row else None
            ),
        }

    # --- 管理台（/api/*）需要的入口 ---------------------------------------

    def list_decisions(self, limit: int = 50) -> list[dict[str, Any]]:
        """审批审计视图：每条告警的决策、审批人、时间与原因。"""
        from tools.helpers import get_db

        return get_db().list_alert_decisions(limit)

    def decide_console(
        self,
        token: str,
        decision: str,
        *,
        alert_decisions: dict[str, str] | None = None,
        decided_by: str = "web",
        reason: str | None = None,
    ) -> dict[str, Any] | None:
        """Web 管理台的决策入口：保留 ``alert_decisions`` 字典与自定义审批人。

        返回 ``None`` 表示 token 不存在或已被处理——页面据此回 404，与迁移前
        的行为一致。
        """
        return self.registry.decide(
            token,
            decision,
            alert_decisions=alert_decisions,
            decided_by=decided_by,
            reason=reason,
        )

    # --- 内部 -------------------------------------------------------------

    def _raise_for_missing(self, token: str) -> None:
        row = _pending_row(token)
        if row is None:
            raise ApprovalNotFound(token)
        if row["status"] == "expired":
            raise ApprovalExpired(token)
        if row["status"] in ("approved", "rejected"):
            raise ApprovalAlreadyDecided(token)
        # 仍是 pending 但不在本进程：由持有它的进程负责决策
        raise ApprovalNotFound(
            token, f"审批项不在本进程的待决策队列中（可能由另一个进程持有）: {token}"
        )

    def _view(self, run: PendingRun) -> ApprovalView:
        now = datetime.now()
        seconds = max(0, int((run.deadline - now).total_seconds()))
        minutes = self.registry.timeout_minutes
        return ApprovalView(
            token=run.token,
            task=run.task,
            product_id=run.product_id,
            status="pending",
            created_at=run.created_at.isoformat(timespec="seconds"),
            expires_at=run.deadline.isoformat(timespec="seconds"),
            seconds_remaining=seconds,
            timeout_minutes=minutes,
            timeout_consequence=(
                f"超过 {minutes} 分钟未确认将自动拒绝并留痕；被拒的 critical "
                "不会发送通知，同批 warning / info 仍按原路径送达。"
            ),
            restored=run.restored,
            alerts=list(run.alerts),
            impact=_impact(run.alerts),
            thread_id=run.thread_id,
        )
