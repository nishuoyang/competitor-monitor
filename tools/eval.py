"""自动化评估 —— 任务成功率追踪。

每次 agent 运行都会以客观的成功信号记录到 eval_runs 表：
运行是否无错误完成，以及（当任务需要告警时）告警是否真正创建。
LLM 从不自评 —— 信号来自数据库状态和运行元数据。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from tools import helpers


def record_run(
    task: str,
    success: bool,
    error: str | None = None,
    tool_calls: int = 0,
    latency_ms: int = 0,
    product_id: str | None = None,
    collection_ok: bool | None = None,
    error_summary: str | None = None,
    run_id: str | None = None,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
) -> dict[str, Any]:
    """Record one agent run for success-rate evaluation.

    Args:
        task: task message (used to group runs of the same task).
        success: whether the run completed its objective.
        error: error message when failed (else None).
        tool_calls: number of tool calls executed.
        latency_ms: wall-clock duration.
        product_id: monitored product covered by this run.
        collection_ok: True when at least one collect_* call succeeded,
            False when all failed, None when collection was not applicable.
        error_summary: first collection or execution error text.

    Returns:
        {"recorded": True, "task": task, "success": success,
         "collection_ok": collection_ok}
    """
    helpers.get_db().insert_eval_run(
        task, success, error, tool_calls, latency_ms,
        product_id=product_id, collection_ok=collection_ok,
        error_summary=error_summary, run_id=run_id,
        prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
    )
    return {
        "recorded": True, "task": task, "success": success,
        "collection_ok": collection_ok,
    }


def eval_summary(days: int = 7) -> dict[str, Any]:
    """Task success rate and latency over the last `days` days.

    Args:
        days: lookback window.

    Returns:
        {"window_days", "total_runs", "success_runs", "success_rate",
         "avg_latency_ms", "max_latency_ms"}
    """
    return helpers.get_db().eval_summary(days)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# --- registrations -------------------------------------------------------

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "eval_summary",
            "description": (
                "Query the automated evaluation summary: task success "
                "rate, average latency, and run counts over the last N "
                "days. Use to report monitoring quality metrics."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "days": {
                        "type": "integer",
                        "description": "Lookback window in days (default 7)",
                    },
                },
                "required": [],
            },
        },
    },
]
