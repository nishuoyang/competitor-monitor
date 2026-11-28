"""作业存储：run 状态映射、幂等键与就绪检查。

对应 docs/api-spec.md 的 4.2（状态映射）、6.1（幂等）与第 8 节（迁移 v3）。
这一层是 ``api/`` 触达持久化的唯一通道：路由不直接 import ``storage``。

三条硬约束：

1. ``agent_runs.status`` 的内部枚举**不改**。对外状态由 :func:`to_public_status`
   映射得到；``rejected`` 刻意映射为 ``succeeded``——拒绝的是「发送通知」这个
   动作，巡检本身是成功的，归到 ``failed`` 会让调度统计误判失败率。
2. 幂等键不做进程内加锁。依赖 SQLite 单写者 + 条件 UPSERT；进程锁在多 worker
   部署下会失效。
3. 迁移只加列加表，旧库可无损升级，旧代码读新库也不会崩。
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Mapping

import config
from storage.database import SCHEMA_VERSION
from tools.helpers import get_db

logger = logging.getLogger(__name__)


class RunStatus(StrEnum):
    """run 的**对外**状态（api-spec 4.2）。内部枚举见 ``_INTERNAL_TO_PUBLIC``。"""

    QUEUED = "queued"
    RUNNING = "running"
    WAITING_HITL = "waiting_hitl"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RunSource(StrEnum):
    """``agent_runs.source`` 的合法取值，也是提交入口的来源标记。"""

    CLI = "cli"
    WEB = "web"
    API = "api"
    SCHEDULER = "scheduler"


_INTERNAL_TO_PUBLIC: dict[str, RunStatus] = {
    "created": RunStatus.QUEUED,
    "running": RunStatus.RUNNING,
    "paused": RunStatus.WAITING_HITL,
    "approved": RunStatus.SUCCEEDED,
    "rejected": RunStatus.SUCCEEDED,
    "done": RunStatus.SUCCEEDED,
    "failed": RunStatus.FAILED,
    "cancelled": RunStatus.CANCELLED,
}

#: 终态不可撤销：重复 cancel 应返回 409 RUN_NOT_CANCELLABLE。
TERMINAL_STATUSES = frozenset(
    {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED}
)

#: 允许取消的来源状态（api-spec 4.2 的状态机）。
CANCELLABLE_STATUSES = frozenset(
    {RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.WAITING_HITL}
)


def to_public_status(internal: str) -> RunStatus:
    """把内部 ``agent_runs.status`` 映射为对外状态。

    Raises:
        ValueError: 内部状态不在已知枚举内。宁可显式失败，也不要把未知状态
            悄悄当成成功——那会把状态机的不一致藏起来。
    """
    try:
        return _INTERNAL_TO_PUBLIC[internal]
    except KeyError:
        raise ValueError(f"unknown internal run status: {internal!r}") from None


def is_terminal(status: RunStatus) -> bool:
    return status in TERMINAL_STATUSES


def is_cancellable(status: RunStatus) -> bool:
    return status in CANCELLABLE_STATUSES


#: 对外状态过滤 → 内部取值集合。``succeeded`` 必须同时包含 done/approved/rejected，
#: 否则「按 succeeded 过滤」会漏掉走完 HITL 的 run。
_PUBLIC_TO_INTERNAL: dict[RunStatus, tuple[str, ...]] = {
    RunStatus.QUEUED: ("created",),
    RunStatus.RUNNING: ("running",),
    RunStatus.WAITING_HITL: ("paused",),
    RunStatus.SUCCEEDED: ("approved", "rejected", "done"),
    RunStatus.FAILED: ("failed",),
    RunStatus.CANCELLED: ("cancelled",),
}


@dataclass(frozen=True)
class RunRecord:
    """一条 run 的对外视图（api-spec 4.1）。

    ``started_at`` 取入库时间：本表没有单独的启动时间列，排队等待不计入。
    ``finished_at`` 在终态时取 ``updated_at``。
    """

    run_id: str
    status: RunStatus
    internal_status: str
    product_id: str | None
    task: str
    source: RunSource
    created_at: str
    started_at: str | None
    finished_at: str | None
    tool_calls: int
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int
    error: str | None


# --- run 生命周期 ----------------------------------------------------------

def create_run(
    *,
    run_id: str,
    thread_id: str,
    task: str,
    product_id: str | None,
    source: RunSource,
    idempotency_key: str | None = None,
) -> None:
    """预创建一条排队态 run（status='created'）。

    必须在入队**之前**完成：worker 启动时用 ``start_agent_run`` 把它翻成
    running，若此时行不存在，行会在 worker 里才被创建，提交方拿到的 run_id
    就查不到排队状态。
    """
    now = datetime.now().isoformat(timespec="seconds")
    get_db().execute(
        "INSERT INTO agent_runs "
        "(run_id, thread_id, task, product_id, status, created_at, updated_at, "
        " source, idempotency_key) "
        "VALUES (?, ?, ?, ?, 'created', ?, ?, ?, ?)",
        (
            run_id, thread_id, task[:500], product_id, now, now,
            str(source), idempotency_key,
        ),
    )


def get_run(run_id: str) -> dict[str, Any] | None:
    return get_db().get_agent_run(run_id)


def list_runs(
    *,
    status: RunStatus | str | None = None,
    product_id: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    where: list[str] = []
    params: list[Any] = []
    if status is not None:
        internal = _PUBLIC_TO_INTERNAL[RunStatus(status)]
        where.append(f"status IN ({', '.join('?' for _ in internal)})")
        params.extend(internal)
    if product_id:
        where.append("product_id = ?")
        params.append(product_id)
    clause = f" WHERE {' AND '.join(where)}" if where else ""
    params.append(min(max(int(limit), 1), 200))
    return get_db().execute(
        f"SELECT * FROM agent_runs{clause} "
        "ORDER BY created_at DESC, run_id DESC LIMIT ?",
        tuple(params),
    )


def list_created_runs() -> list[dict[str, Any]]:
    """排队中（created）的 run，用于进程启动后的重排。"""
    return get_db().execute(
        "SELECT * FROM agent_runs WHERE status = 'created' "
        "ORDER BY created_at ASC"
    )


def delete_run(run_id: str) -> None:
    """删除一条**尚未执行**的 run（只允许 created，防止误删真实作业）。"""
    get_db().execute(
        "DELETE FROM agent_runs WHERE run_id = ? AND status = 'created'",
        (run_id,),
    )


def to_run_record(row: dict[str, Any]) -> RunRecord:
    internal = row["status"]
    status = to_public_status(internal)
    raw_source = row.get("source") or RunSource.CLI.value
    try:
        source = RunSource(raw_source)
    except ValueError:
        logger.warning("unknown run source %r; falling back to cli", raw_source)
        source = RunSource.CLI
    return RunRecord(
        run_id=row["run_id"],
        status=status,
        internal_status=internal,
        product_id=row.get("product_id"),
        task=row["task"],
        source=source,
        created_at=row["created_at"],
        started_at=None if internal == "created" else row["created_at"],
        finished_at=row["updated_at"] if is_terminal(status) else None,
        tool_calls=int(row.get("tool_calls") or 0),
        prompt_tokens=int(row.get("prompt_tokens") or 0),
        completion_tokens=int(row.get("completion_tokens") or 0),
        latency_ms=int(row.get("latency_ms") or 0),
        error=row.get("error"),
    )


def request_cancel(run_id: str) -> str | None:
    """置取消标记；排队态直接落终态。

    Returns:
        置位后的内部状态；``None`` 表示该 run 已是终态、不可取消。
        单条 SQL 完成「读取-判断-写入」，避免与 worker 的启动竞争。
    """
    now = datetime.now().isoformat(timespec="seconds")
    rows = get_db().execute(
        "UPDATE agent_runs SET "
        "cancel_requested_at = COALESCE(cancel_requested_at, ?), "
        "status = CASE WHEN status = 'created' THEN 'cancelled' ELSE status END, "
        "updated_at = ? "
        "WHERE run_id = ? AND status IN ('created', 'running', 'paused') "
        "RETURNING status",
        (now, now, run_id),
    )
    return rows[0]["status"] if rows else None


def is_cancel_requested(run_id: str | None) -> bool:
    """协作式取消的唯一判定；worker 在启动前与每次 ReAct 迭代前各查一次。"""
    if not run_id:
        return False
    rows = get_db().execute(
        "SELECT cancel_requested_at FROM agent_runs WHERE run_id = ?", (run_id,)
    )
    return bool(rows and rows[0]["cancel_requested_at"])


def mark_cancelled(run_id: str) -> None:
    get_db().update_agent_run(run_id, status="cancelled")


def mark_failed(run_id: str, error: str) -> None:
    """把仍在执行的 run 标失败；终态（含 cancelled）不覆盖。"""
    row = get_run(run_id)
    if row is None or row["status"] not in ("created", "running"):
        return
    get_db().update_agent_run(run_id, status="failed", error=error)


@dataclass(frozen=True)
class IdempotencyRecord:
    """``api_idempotency`` 的一行。"""

    key: str
    run_id: str
    request_hash: str
    created_at: str


@dataclass(frozen=True)
class Readiness:
    """``/readyz`` 的判定结果，附带可展示的原因。"""

    ready: bool
    schema_version: int | None
    expected_schema_version: int
    reason: str | None = None


def request_fingerprint(payload: Mapping[str, Any]) -> str:
    """请求体的稳定指纹，用于区分「同 key 同 body」与「同 key 不同 body」。

    排序键 + 紧凑分隔符，保证同一份语义内容得到同一个哈希（dict 顺序无关）。
    """
    canonical = json.dumps(
        payload, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"), default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _ttl_hours(ttl_hours: int | None) -> int:
    return config.RUN_TTL_HOURS if ttl_hours is None else ttl_hours


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _cutoff(ttl_hours: int | None) -> str:
    return _iso(datetime.now() - timedelta(hours=_ttl_hours(ttl_hours)))


def _read_idempotency(key: str) -> IdempotencyRecord | None:
    rows = get_db().execute(
        "SELECT key, run_id, request_hash, created_at "
        "FROM api_idempotency WHERE key = ?",
        (key,),
    )
    return IdempotencyRecord(**rows[0]) if rows else None


def get_idempotency(key: str, *, ttl_hours: int | None = None) -> IdempotencyRecord | None:
    """读取仍然有效的幂等记录；过期记录等同不存在（可被重新占用）。"""
    record = _read_idempotency(key)
    if record is None:
        return None
    if record.created_at < _cutoff(ttl_hours):
        return None
    return record


def record_idempotency(
    key: str,
    run_id: str,
    request_hash: str,
    *,
    ttl_hours: int | None = None,
) -> tuple[IdempotencyRecord, bool]:
    """登记一次幂等键占用。

    Returns:
        ``(record, created)``。``created=True`` 表示本次写入生效（新键，或旧记录
        已过 TTL 被顶替）；``created=False`` 表示键仍被占用，返回的是**先到者**
        的记录——调用方据此比较 ``request_hash``：相同则复用 ``run_id``，不同则
        返回 409 INVALID_ARGUMENT。
    """
    db = get_db()
    now = _iso(datetime.now())
    cutoff = _cutoff(ttl_hours)
    # 条件 UPSERT：只有「已过期」的旧行才允许被顶替，未过期的行保持先到者的
    # run_id。RETURNING 用来区分「写成功」与「被唯一键挡住」，不需要额外读。
    sql = (
        "INSERT INTO api_idempotency (key, run_id, request_hash, created_at) "
        "VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET "
        "run_id = excluded.run_id, "
        "request_hash = excluded.request_hash, "
        "created_at = excluded.created_at "
        "WHERE api_idempotency.created_at < ? "
        "RETURNING key"
    )
    for _ in range(2):
        if db.execute(sql, (key, run_id, request_hash, now, cutoff)):
            return IdempotencyRecord(key, run_id, request_hash, now), True
        existing = _read_idempotency(key)
        if existing is not None:
            return existing, False
        # 极窄竞态：读回之前记录被 cleanup 删除。重试一次即可。
    raise RuntimeError(
        f"idempotency record {key!r} kept disappearing between write and read-back"
    )


def purge_expired_idempotency(*, ttl_hours: int | None = None) -> int:
    """删除过期幂等记录，返回删除条数（由 cleanup 任务调用）。"""
    rows = get_db().execute(
        "DELETE FROM api_idempotency WHERE created_at < ? RETURNING key",
        (_cutoff(ttl_hours),),
    )
    return len(rows)


def forget_idempotency(key: str) -> None:
    """丢弃一个幂等键（run 创建失败或键指向不存在的 run 时自愈用）。"""
    get_db().execute("DELETE FROM api_idempotency WHERE key = ?", (key,))


def find_run_by_thread(thread_id: str) -> dict[str, Any] | None:
    """按 checkpoint thread 找 run（审批记录只带 thread_id，不带 run_id）。"""
    if not thread_id:
        return None
    rows = get_db().execute(
        "SELECT * FROM agent_runs WHERE thread_id = ? "
        "ORDER BY created_at DESC LIMIT 1",
        (thread_id,),
    )
    return rows[0] if rows else None


def readiness() -> Readiness:
    """``/readyz`` 的判定：数据库可达且 schema 已迁移到当前版本。

    这里不抛异常——探针必须永远能给出答复。
    """
    try:
        rows = get_db().execute("SELECT version FROM schema_version WHERE id = 1")
    except Exception as exc:  # noqa: BLE001 — 探针不向上抛
        logger.warning("readyz: database unreachable: %s", exc)
        return Readiness(
            ready=False,
            schema_version=None,
            expected_schema_version=SCHEMA_VERSION,
            reason="数据库不可达",
        )
    version = int(rows[0]["version"]) if rows else None
    if version is None:
        return Readiness(
            ready=False,
            schema_version=None,
            expected_schema_version=SCHEMA_VERSION,
            reason="schema_version 未初始化",
        )
    if version < SCHEMA_VERSION:
        return Readiness(
            ready=False,
            schema_version=version,
            expected_schema_version=SCHEMA_VERSION,
            reason=f"schema 版本落后: {version} < {SCHEMA_VERSION}",
        )
    return Readiness(
        ready=True,
        schema_version=version,
        expected_schema_version=SCHEMA_VERSION,
    )
