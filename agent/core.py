"""Agent core: langgraph-driven monitoring pipeline with Human-in-the-Loop.

The LLM decides and orchestrates via OpenAI Function Calling; all precise
logic (severity gating, approval routing) runs as deterministic graph
nodes. The graph:

    fetch_analyze -> gate -> notify -> report
                     ├─ critical -> confirm (HITL interrupt)
                     │              ├─ approved -> notify -> report
                     │              └─ rejected -> report (rejection recorded)
                     └─ warning/info/none -> notify (if any) -> report

Key rule: the LLM never sends notifications inside its ReAct loop — it
only creates alerts. The `notify` graph node delivers them, so the HITL
gate genuinely controls whether anything is pushed.
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from openai import OpenAI

import config
from agent.prompts import SYSTEM_PROMPT
from tools import alert as alert_tools
from tools import baseline as baseline_tools
from tools import collector as collector_tools
from tools import eval as eval_tools
from tools import notifier as notifier_tools
from tools import registry as registry_tools
from tools import report as report_tools

MAX_STEPS = 15  # ReAct iterations per run, hard cap to bound cost

THREAD_ID = "monitor-run"  # one checkpoint thread; HITL resumes on it
THREAD_PREFIX = "monitor-run-"  # per-task thread ids


class AgentError(Exception):
    """Raised when the agent cannot complete a run."""


class AgentState(TypedDict, total=False):
    """Shared graph state."""

    user_message: str
    messages: list[dict[str, Any]]  # OpenAI-style chat messages (full transcript)
    pending_alert: dict[str, Any] | None  # alert awaiting human confirmation
    approval: str | None  # "approved" | "rejected" from the HITL gate
    final_answer: str


# Tool dispatch table: name -> callable with **kwargs.
_TOOL_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "collect_latest_release": collector_tools.collect_latest_release,
    "collect_product_price": collector_tools.collect_product_price,
    "collect_appstore_rating": collector_tools.collect_appstore_rating,
    "get_baseline": baseline_tools.get_baseline,
    "compare_metrics": baseline_tools.compare_metrics,
    "get_statistics": baseline_tools.get_statistics,
    "detect_outliers": baseline_tools.detect_outliers,
    "predict_trend": baseline_tools.predict_trend,
    "create_alert": alert_tools.create_alert,
    "check_duplicate_alert": alert_tools.check_duplicate_alert,
    "send_console_alert": notifier_tools.send_console_alert,
    "send_webhook_alert": notifier_tools.send_webhook_alert,
    "generate_report": report_tools.generate_report,
    "eval_summary": eval_tools.eval_summary,
    "register_product": registry_tools.register_product,
    "list_products": registry_tools.list_products,
    "unregister_product": registry_tools.unregister_product,
}


def _build_tools() -> list[dict[str, Any]]:
    """Merge tool specifications from all tool modules."""
    specs: list[dict[str, Any]] = []
    for module in (
        collector_tools,
        baseline_tools,
        alert_tools,
        notifier_tools,
        report_tools,
        eval_tools,
        registry_tools,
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


class ApprovalProvider:
    """Abstraction for human confirmation. CLI implementation in main.py.

    A webhook/group-chat provider can be added later without touching the
    graph — implement the same ``confirm`` signature and pass it in.
    """

    def confirm(self, alert: dict[str, Any]) -> str:
        """Ask the human whether to send the alert.

        Args:
            alert: pending alert dict (product_id, severity, detail, ...).

        Returns:
            "approved" or "rejected".
        """
        raise NotImplementedError


class _AutoApprove(ApprovalProvider):
    """Default provider: auto-approve (scheduler / non-interactive runs)."""

    def confirm(self, alert: dict[str, Any]) -> str:
        return "approved"


class Agent:
    """Langgraph monitoring pipeline with HITL gating.

    Args:
        model: OpenAI model name (defaults to config.OPENAI_MODEL).
        approval_provider: how to ask the human when a critical alert is
            pending. Defaults to auto-approve (scheduler-friendly); pass a
            CLI provider for interactive runs.
    """

    def __init__(
        self,
        model: str | None = None,
        approval_provider: ApprovalProvider | None = None,
    ) -> None:
        if not config.OPENAI_API_KEY:
            raise AgentError(
                "OPENAI_API_KEY is not set. Copy .env.example to .env and fill it in."
            )
        self.model = model or config.OPENAI_MODEL
        self.client = OpenAI(
            api_key=config.OPENAI_API_KEY, base_url=config.OPENAI_BASE_URL
        )
        self.tools = _build_tools()
        self.approval_provider = approval_provider or _AutoApprove()
        # Compiled lazily per run: the checkpointer binds the DB connection
        # at compile time, so compiling here would pin a stale connection
        # when tests swap the database between runs.
        self.graph = None

    def _ensure_graph(self) -> Any:
        """Compile the graph once per process, binding the current DB."""
        if self.graph is None:
            self.graph = self._build_graph()
        return self.graph

    # --- graph definition -------------------------------------------------

    def _build_graph(self) -> Any:
        g = StateGraph(AgentState)
        g.add_node("fetch_analyze", self._node_fetch_analyze)
        g.add_node("confirm", self._node_confirm)
        g.add_node("notify", self._node_notify)
        g.add_node("report", self._node_report)

        g.add_edge(START, "fetch_analyze")
        g.add_conditional_edges(
            "fetch_analyze",
            self._route_after_fetch,
            {"confirm": "confirm", "notify": "notify"},
        )
        g.add_edge("confirm", "notify")
        g.add_edge("notify", "report")
        g.add_edge("report", END)
        return g.compile(checkpointer=self._checkpointer())

    def _checkpointer(self) -> Any:
        """SQLite-backed checkpoint store (survives process restarts).

        Dedicated connection with check_same_thread=False (langgraph runs
        nodes on worker threads) and WAL journal mode so checkpoint writes
        don't contend with the shared Database connection's file lock.
        """
        import sqlite3

        from langgraph.checkpoint.sqlite import SqliteSaver

        conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        self._checkpoint_conn = conn
        return SqliteSaver(conn)

    # --- routing ----------------------------------------------------------

    def _route_after_fetch(self, state: AgentState) -> str:
        """Deterministic gate: only critical alerts pause for confirmation.

        pending_alert was set by the fetch_analyze node (it scans the
        transcript for the last create_alert call). This routing function
        only decides the branch — no state mutation here.
        """
        alert = state.get("pending_alert")
        if alert and alert.get("severity") == "critical":
            return "confirm"
        return "notify"

    @staticmethod
    def _last_created_alert(messages: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Extract the last create_alert tool call from the transcript.

        Merges the call args with the tool response, so the pending alert
        carries the REAL alert_id from the DB (the LLM's args don't include
        it). Also surfaces the response's suppressed/escalated flags.
        """
        last_args: dict[str, Any] | None = None
        last_result: dict[str, Any] | None = None
        for msg in messages:
            if msg.get("role") == "assistant":
                for call in msg.get("tool_calls") or []:
                    if call["function"]["name"] == "create_alert":
                        try:
                            args = json.loads(call["function"]["arguments"] or "{}")
                        except json.JSONDecodeError:
                            continue
                        if args:
                            last_args = args
            elif msg.get("role") == "tool" and last_args is not None:
                # The tool result right after a create_alert call.
                try:
                    result = json.loads(msg.get("content") or "{}")
                except json.JSONDecodeError:
                    result = {}
                if isinstance(result, dict) and "alert_id" in result:
                    last_result = result

        if last_args is None:
            return None
        alert = dict(last_args)
        if last_result:
            alert["alert_id"] = last_result.get("alert_id")
            alert["suppressed"] = last_result.get("suppressed", False)
            alert["escalated"] = last_result.get("escalated", False)
        return alert

    # --- nodes ------------------------------------------------------------

    def _node_fetch_analyze(self, state: AgentState) -> AgentState:
        """ReAct loop: LLM collects data, compares against baseline and
        creates alerts. Notifications are NOT sent here (see module doc).
        """
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": state["user_message"]},
        ]

        for _ in range(MAX_STEPS):
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                tools=self.tools,
                max_tokens=config.OPENAI_MAX_TOKENS,
            )
            message = response.choices[0].message
            tool_calls = message.tool_calls

            if not tool_calls:
                # LLM finished; its final content is the report. Extract the
                # last created alert so the routing gate can see it.
                return {
                    "messages": messages,
                    "final_answer": message.content or "(agent returned empty answer)",
                    "pending_alert": self._last_created_alert(messages),
                }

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

    def _node_confirm(self, state: AgentState) -> AgentState:
        """HITL gate: pause and ask the human (only reached for critical).

        interrupt() suspends the graph; the resume value arrives as the
        return of the next invoke with Command(resume=...).
        """
        alert = state["pending_alert"]
        decision = interrupt(alert)  # True (approved) / False (rejected)
        return {"approval": "approved" if decision else "rejected"}

    def _node_notify(self, state: AgentState) -> AgentState:
        """Deliver the alert via webhook (or record a rejection)."""
        alert = state.get("pending_alert")
        if not alert:
            return {}

        if state.get("approval") == "rejected":
            return {
                "final_answer": (
                    f"告警 {alert.get('product_id')} 已创建（id={alert.get('alert_id', '?')}），"
                    f"但被人工拒绝发送通知。"
                )
            }
        self._notify(alert)
        return {}

    def _node_report(self, state: AgentState) -> AgentState:
        """Final report is the LLM's last message content."""
        return state

    # --- helpers ----------------------------------------------------------

    def _notify(self, alert: dict[str, Any]) -> None:
        """Deliver the alert via the configured channels."""
        message = (
            f"[告警] {alert.get('product_id')} "
            f"severity={alert.get('severity')} {alert.get('detail', '')}"
        )
        result = notifier_tools.send_webhook_alert(message)
        if not any(r.get("sent") for r in result.get("results", [])):
            notifier_tools.send_console_alert(message)

    def _dispatch(self, call: Any) -> str:
        """Execute one tool call; returns the serialized observation."""
        name = call.function.name
        try:
            args = json.loads(call.function.arguments or "{}")
        except json.JSONDecodeError as e:
            return json.dumps(
                {
                    "error": f"Invalid tool arguments JSON: {e}",
                    "args": call.function.arguments,
                },
                ensure_ascii=False,
            )

        func = _TOOL_FUNCTIONS.get(name)
        if func is None:
            return json.dumps({"error": f"Unknown tool: {name}"}, ensure_ascii=False)
        try:
            result = func(**args)
            return json.dumps(result, ensure_ascii=False, default=str)
        except Exception as e:  # keep loop alive: report, let agent decide
            return json.dumps(
                {"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False
            )

    # --- public API -------------------------------------------------------

    def run(self, user_message: str) -> tuple[str, dict[str, Any] | None]:
        """Start (or resume) a pipeline run.

        Args:
            user_message: the task for the agent. Passing the same message
                again after a pause resumes the suspended run.

        Returns:
            (final_answer, pending_alert) — pending_alert is set when the
            run paused at the HITL gate awaiting human confirmation.
        """
        thread = self._thread_id(user_message)
        self._last_message = user_message
        config_dict = {"configurable": {"thread_id": thread}}
        start = time.monotonic()
        graph = self._ensure_graph()
        try:
            result = graph.invoke(
                {"user_message": user_message}, config=config_dict
            )
        except RuntimeError:
            # A checkpoint already exists for this thread: resume it.
            result = graph.invoke(
                Command(resume=True), config=config_dict
            )
        except Exception as e:
            # Failed run — record the failure signal, then re-raise.
            self._record_eval(
                task=user_message,
                success=False,
                latency_ms=int((time.monotonic() - start) * 1000),
                error=str(e),
            )
            raise
        latency_ms = int((time.monotonic() - start) * 1000)

        checkpoint = self.graph.get_state(config_dict)
        interrupted = bool(checkpoint and checkpoint.next)
        if not interrupted:
            # Completed without a pause — record the eval signal now.
            self._record_eval(
                task=user_message, success=True, latency_ms=latency_ms
            )
        pending = result.get("pending_alert") if interrupted else None
        return result.get("final_answer", ""), pending

    def resume(self, decision: bool) -> str:
        """Resume the most recently paused run with the human's decision.

        Args:
            decision: True to approve (send the alert), False to reject.

        Returns:
            The final answer of the completed run.
        """
        thread = self._thread_id(self._last_message)
        start = time.monotonic()
        result = self._ensure_graph().invoke(
            Command(resume=decision),
            config={"configurable": {"thread_id": thread}},
        )
        # The run completed (or paused again): record the evaluation signal.
        self._record_eval(
            task=self._last_message,
            success=True,
            latency_ms=int((time.monotonic() - start) * 1000),
        )
        return result.get("final_answer", "")

    def _record_eval(
        self, task: str, success: bool, latency_ms: int, error: str | None = None
    ) -> None:
        """Record one completed run for success-rate evaluation."""
        eval_tools.record_run(
            task=task[:200],
            success=success,
            error=error,
            tool_calls=0,  # tool count tracked in _node_fetch_analyze
            latency_ms=latency_ms,
        )

    @staticmethod
    def _thread_id(user_message: str) -> str:
        """Stable per-task thread id — one checkpoint per task message."""
        import hashlib

        return THREAD_PREFIX + hashlib.md5(user_message.encode()).hexdigest()[:12]
