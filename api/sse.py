"""SSE 事件流（api-spec 6.3）——**降级实现**。

降级的理由（已记入 api-spec 第 6.3 节）：现有 agent 用 ``graph.invoke`` 一次
跑完整张图，LangGraph 不会给出 ``tool_call`` 级的中间事件；要拿到它得把执行
模型换成 ``graph.stream`` 并在节点里写 custom stream，风险与收益不成比例。

因此本阶段只推四种事件：

- ``status``：状态发生变化时推一条（含 queued → running → waiting_hitl → …）
- ``hitl``：进入 ``waiting_hitl`` 时推一次审批凭据
- ``done``：进入终态时推一条并结束流
- ``error``：流本身出错（如超过最长订阅时间）

``tool_call`` 缺口由客户端轮询 ``GET /v1/runs/{id}`` 补齐。

``Last-Event-ID`` 支持重连续播：每个 run 缓存最近 100 条事件，序号按 run
递增；游标落到窗口之外时，改发一条当前 ``status`` 让客户端重新对齐。
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from typing import Any, Iterator

from service.jobstore import TERMINAL_STATUSES, RunRecord, RunStatus

#: 每个 run 保留的事件条数（api-spec 6.3：最近 100 条）。
EVENT_WINDOW = 100

#: 默认轮询间隔与最长订阅时长（与 HITL 默认超时一致）。
POLL_SECONDS = 1.0
MAX_STREAM_SECONDS = 1800.0


class EventLog:
    """按 run 分桶的有界事件缓存。"""

    def __init__(self, window: int = EVENT_WINDOW) -> None:
        self._window = window
        self._events: dict[str, list[tuple[str, str, dict[str, Any]]]] = {}
        self._seq: dict[str, int] = {}
        self._lock = threading.Lock()

    def append(self, run_id: str, event: str, data: dict[str, Any]):
        with self._lock:
            seq = self._seq.get(run_id, 0) + 1
            self._seq[run_id] = seq
            item = (str(seq), event, data)
            bucket = self._events.setdefault(run_id, [])
            bucket.append(item)
            del bucket[: -self._window]
            return item

    def since(self, run_id: str, last_event_id: str):
        """返回游标之后的事件；``None`` 表示游标已滑出窗口。"""
        with self._lock:
            bucket = list(self._events.get(run_id, []))
        try:
            last = int(last_event_id)
        except (TypeError, ValueError):
            # 客户端给了个无法解析的 id：当作全新连接处理
            return []
        if not bucket:
            return []
        if last < int(bucket[0][0]) - 1:
            return None
        return [item for item in bucket if int(item[0]) > last]


EVENT_LOG = EventLog()


def frame(item: tuple[str, str, dict[str, Any]]) -> str:
    event_id, event, data = item
    payload = json.dumps(data, ensure_ascii=False, default=str)
    return f"id: {event_id}\nevent: {event}\ndata: {payload}\n\n"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _status_data(record: RunRecord) -> dict[str, Any]:
    return {
        "run_id": record.run_id,
        "status": str(record.status),
        "at": _now(),
    }


def _done_data(record: RunRecord) -> dict[str, Any]:
    return {
        "status": str(record.status),
        # reports 表当前没有 run_id 关联，先返回 null，不编造
        "report_id": None,
        "metrics": {
            "tool_calls": record.tool_calls,
            "prompt_tokens": record.prompt_tokens,
            "completion_tokens": record.completion_tokens,
            "latency_ms": record.latency_ms,
        },
    }


def run_event_stream(
    service: Any,
    run_id: str,
    last_event_id: str | None = None,
    *,
    poll_seconds: float = POLL_SECONDS,
    max_seconds: float = MAX_STREAM_SECONDS,
) -> Iterator[str]:
    """生成一个 run 的事件流；调用方需先确认 run 存在。"""
    sent_status: str | None = None
    sent_hitl: str | None = None

    if last_event_id:
        replay = EVENT_LOG.since(run_id, last_event_id)
        if replay is None:
            # 游标超出窗口：用当前状态重发一条，客户端据此重新对齐
            record = service.get(run_id)
            sent_status = str(record.status)
            yield frame(EVENT_LOG.append(run_id, "status", _status_data(record)))
        else:
            for item in replay:
                yield frame(item)
                if item[1] == "status":
                    sent_status = item[2].get("status")
                elif item[1] == "hitl":
                    sent_hitl = item[2].get("token")
                elif item[1] in ("done", "error"):
                    # 终态已经推过，重连无需再补一条
                    return

    deadline = time.monotonic() + max_seconds
    while True:
        record = service.get(run_id)

        if str(record.status) != sent_status:
            sent_status = str(record.status)
            yield frame(EVENT_LOG.append(run_id, "status", _status_data(record)))

        if record.status is RunStatus.WAITING_HITL:
            approval = service.approval_for(record)
            if approval is not None and approval.token != sent_hitl:
                sent_hitl = approval.token
                yield frame(
                    EVENT_LOG.append(
                        run_id,
                        "hitl",
                        {
                            "token": approval.token,
                            "expires_at": approval.expires_at,
                            "pending_alerts": approval.pending_alerts,
                        },
                    )
                )

        if record.status in TERMINAL_STATUSES:
            yield frame(EVENT_LOG.append(run_id, "done", _done_data(record)))
            return

        if time.monotonic() >= deadline:
            yield frame(
                EVENT_LOG.append(
                    run_id,
                    "error",
                    {
                        "code": "INTERNAL",
                        "message": "事件流超过最长订阅时间，请重新连接",
                    },
                )
            )
            return

        time.sleep(poll_seconds)
