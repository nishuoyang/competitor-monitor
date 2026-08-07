"""Agent core: the ReAct loop driven by OpenAI Function Calling.

The loop is intentionally small: the LLM decides which tool to call next,
the tool registry dispatches to deterministic Python, and the result comes
back as the next observation. All state lives in SQLite, not in the model.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from openai import OpenAI

import config
from agent.prompts import SYSTEM_PROMPT
from tools import alert as alert_tools
from tools import baseline as baseline_tools
from tools import collector as collector_tools
from tools import notifier as notifier_tools

MAX_STEPS = 15  # ReAct iterations per run, hard cap to bound cost


class AgentError(Exception):
    """Raised when the agent cannot complete a run."""


# Tool dispatch table: name -> callable with **kwargs. Docstrings of the
# callables double as the OpenAI function descriptions (see _build_tools).
_TOOL_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "collect_latest_release": collector_tools.collect_latest_release,
    "collect_product_price": collector_tools.collect_product_price,
    "collect_appstore_rating": collector_tools.collect_appstore_rating,
    "get_baseline": baseline_tools.get_baseline,
    "compare_metrics": baseline_tools.compare_metrics,
    "get_statistics": baseline_tools.get_statistics,
    "create_alert": alert_tools.create_alert,
    "check_duplicate_alert": alert_tools.check_duplicate_alert,
    "send_console_alert": notifier_tools.send_console_alert,
    "send_webhook_alert": notifier_tools.send_webhook_alert,
}


def _build_tools() -> list[dict[str, Any]]:
    """Merge tool specifications from all tool modules.

    Each module exports TOOL_SPECS, OpenAI-format function definitions.
    """
    specs: list[dict[str, Any]] = []
    for module in (
        collector_tools,
        baseline_tools,
        alert_tools,
        notifier_tools,
    ):
        specs.extend(module.TOOL_SPECS)
    return specs


def build_task_message(repo: str | None, task: str | None) -> str:
    """Compose the initial user message for a manual check run."""
    if repo:
        return (
            f"请对 GitHub 仓库 {repo} 执行一次竞品巡检：采集最新 release，"
            f"与基线对比，异常则告警并通知。"
        )
    if task:
        return task
    return "执行一次例行竞品巡检。"


class Agent:
    """ReAct agent over OpenAI Function Calling.

    Args:
        model: OpenAI model name (defaults to config.OPENAI_MODEL).
    """

    def __init__(self, model: str | None = None) -> None:
        if not config.OPENAI_API_KEY:
            raise AgentError(
                "OPENAI_API_KEY is not set. Copy .env.example to .env and fill it in."
            )
        self.model = model or config.OPENAI_MODEL
        self.client = OpenAI(
            api_key=config.OPENAI_API_KEY, base_url=config.OPENAI_BASE_URL
        )
        self.tools = _build_tools()
        self._step = 0

    def run(self, user_message: str) -> str:
        """Run the ReAct loop for one task. Returns the final answer.

        Raises:
            AgentError: if the loop hits the step cap or the API fails.
        """
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_message},
        ]

        for self._step in range(MAX_STEPS):
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                tools=self.tools,
                max_tokens=config.OPENAI_MAX_TOKENS,
            )
            message = response.choices[0].message
            tool_calls = message.tool_calls

            if not tool_calls:
                # No tool call: the agent considers the task done.
                return message.content or "(agent returned empty answer)"

            messages.append(message.model_dump())
            for call in tool_calls:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": self._dispatch(call),
                    }
                )

        raise AgentError(f"Agent exceeded max steps ({MAX_STEPS}) without finishing")

    def _dispatch(self, call: Any) -> str:
        """Execute one tool call; returns the serialized observation."""
        name = call.function.name
        try:
            args = json.loads(call.function.arguments or "{}")
        except json.JSONDecodeError as e:
            return json.dumps(
                {"error": f"Invalid tool arguments JSON: {e}", "args": call.function.arguments},
                ensure_ascii=False,
            )

        func = _TOOL_FUNCTIONS.get(name)
        if func is None:
            return json.dumps(
                {"error": f"Unknown tool: {name}"}, ensure_ascii=False
            )
        try:
            result = func(**args)
            return json.dumps(result, ensure_ascii=False, default=str)
        except Exception as e:  # keep loop alive: report, let agent decide
            return json.dumps(
                {"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False
            )
