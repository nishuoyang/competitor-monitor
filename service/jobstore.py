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
