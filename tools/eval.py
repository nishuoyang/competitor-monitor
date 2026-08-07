"""Automated evaluation — Task Success Rate tracking.

Each agent run is recorded in the eval_runs table with an objective
success signal: did the run complete without error, and (when the task
required an alert) was the alert actually created. The LLM never scores
itself — the signals come from DB state and run metadata.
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
) -> dict[str, Any]:
    """Record one agent run for success-rate evaluation.

    Args:
        task: task message (used to group runs of the same task).
        success: whether the run completed its objective.
        error: error message when failed (else None).
        tool_calls: number of tool calls executed.
        latency_ms: wall-clock duration.

    Returns:
        {"recorded": True, "task": task, "success": success}
    """
    helpers.get_db().insert_eval_run(task, success, error, tool_calls, latency_ms)
    return {"recorded": True, "task": task, "success": success}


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
