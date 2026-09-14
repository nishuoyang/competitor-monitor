"""Agent 核心：基于 langgraph 的监控流水线，内置人类介入（HITL）机制。

LLM 通过 OpenAI Function Calling 做决策与编排；所有精确逻辑
（severity 门控、审批路由）由确定性的图节点执行。图结构：

    fetch_analyze -> gate -> notify -> report
                     ├─ critical -> confirm（HITL 中断）
                     │              ├─ approved -> notify -> report
                     │              └─ rejected -> report（记录拒绝）
                     └─ warning/info/none -> notify（如有告警）-> report

关键规则：LLM 在自己的 ReAct 循环里绝不发送通知——它只创建告警。
通知由 `notify` 图节点发出，因此 HITL 门控真正掌控是否推送。
"""

from __future__ import annotations

import json
import sys
import time
from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from openai import OpenAI

import config
from agent.prompts import SYSTEM_PROMPT
from explain import generator as explain_generator
from explain import render as explain_render
from explain import search as explain_search
from explain import signals as explain_signals
from tools import alert as alert_tools
from tools import baseline as baseline_tools
from tools import collector as collector_tools
from tools import eval as eval_tools
from tools import notifier as notifier_tools
from tools import product_web as product_web_tools
from tools import registry as registry_tools
from tools import report as report_tools
from tools.helpers import get_db

MAX_STEPS = 15  # ReAct iterations per run, hard cap to bound cost

THREAD_ID = "monitor-run"  # one checkpoint thread; HITL resumes on it
THREAD_PREFIX = "monitor-run-"  # per-task thread ids


class AgentError(Exception):
    """Raised when the agent cannot complete a run."""


class AgentState(TypedDict, total=False):
    """Shared graph state."""

    user_message: str
    messages: list[dict[str, Any]]  # OpenAI-style chat messages (full transcript)
    pending_alerts: list[dict[str, Any]]  # all alerts from this run; critical ones pause for HITL
    explanations: dict[int, dict[str, Any]]  # alert_id -> explanation
    approval: str | None  # "approved" | "rejected" from the HITL gate
    final_answer: str


# Tool dispatch table: name -> callable with **kwargs.
_TOOL_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "collect_latest_release": collector_tools.collect_latest_release,
    "collect_product_price": collector_tools.collect_product_price,
    "collect_feed_price": product_web_tools.collect_feed_price,
    "collect_jsonld_price": product_web_tools.collect_jsonld_price,
    "discover_sitemap_urls": product_web_tools.discover_sitemap_urls,
    "collect_appstore_rating": collector_tools.collect_appstore_rating,
    "get_baseline": baseline_tools.get_baseline,
    "compare_metrics": baseline_tools.compare_metrics,
    "compare_version_change": baseline_tools.compare_version_change,
    "get_statistics": baseline_tools.get_statistics,
    "detect_outliers": baseline_tools.detect_outliers,
    "predict_trend": baseline_tools.predict_trend,
    "create_alert": alert_tools.create_alert,
    "check_duplicate_alert": alert_tools.check_duplicate_alert,
    # send_console_alert / send_webhook_alert are NOT registered here.
    # They are internal-only — called directly by _notify(), never exposed
    # to the LLM via Function Calling (prevents HITL bypass).
    "generate_report": report_tools.generate_report,
    "eval_summary": eval_tools.eval_summary,
    "register_product": registry_tools.register_product,
    "list_products": registry_tools.list_products,
    "unregister_product": registry_tools.unregister_product,
}

_COLLECT_TOOL_PREFIX = "collect_"
_ERROR_SUMMARY_MAX = 500


def _collection_outcome(
    messages: list[dict[str, Any]],
) -> tuple[bool | None, str | None]:
    """Derive whether this run actually collected data, from the transcript.

    Returns (None, None) when the run made no collect_* call at all — those
    runs are excluded from the collection rate instead of being counted as
    failures. A collect_* result carrying an "error" key counts as failed,
    mirroring how _dispatch reports tool exceptions.
    """
    pending: dict[str, str] = {}
    results: list[str | None] = []
    for msg in messages:
        if msg.get("role") == "assistant":
            for call in msg.get("tool_calls") or []:
                name = (call.get("function") or {}).get("name") or ""
                if name.startswith(_COLLECT_TOOL_PREFIX):
                    pending[call.get("id")] = name
        elif msg.get("role") == "tool":
            if pending.pop(msg.get("tool_call_id"), None) is None:
                continue
            try:
                payload = json.loads(msg.get("content") or "{}")
            except json.JSONDecodeError:
                payload = {}
            error = payload.get("error") if isinstance(payload, dict) else None
            results.append(str(error) if error else None)

    if not results:
        return None, None
    errors = [e for e in results if e]
    if len(errors) == len(results):
        return False, errors[0][:_ERROR_SUMMARY_MAX]
    return True, None


def _build_tools() -> list[dict[str, Any]]:
    """Merge tool specifications from all tool modules.

    notifier_tools is intentionally excluded — notification tools must NOT
    be visible to the LLM. The pipeline's notify node calls them directly
    as Python functions, so the LLM can never bypass the HITL gate by
    invoking send_webhook_alert on its own.
    """
    specs: list[dict[str, Any]] = []
    for module in (
        collector_tools,
        product_web_tools,
        baseline_tools,
        alert_tools,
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

    def confirm(self, alerts: list[dict[str, Any]]) -> str:
        """Ask the human whether to send the critical alerts.

        Args:
            alerts: list of critical pending alert dicts (product_id,
                severity, detail, alert_id, escalated, ...).

        Returns:
            "approved" or "rejected".
        """
        raise NotImplementedError


class _AutoApprove(ApprovalProvider):
    """Default provider: auto-approve (scheduler / non-interactive runs)."""

    def confirm(self, alerts: list[dict[str, Any]]) -> str:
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
        g.add_node("explain", self._node_explain)
        g.add_node("confirm", self._node_confirm)
        g.add_node("notify", self._node_notify)
        g.add_node("report", self._node_report)

        g.add_edge(START, "fetch_analyze")
        g.add_edge("fetch_analyze", "explain")
        g.add_conditional_edges(
            "explain",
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
        """Deterministic gate: pause for confirmation if ANY alert is critical.

        pending_alerts was populated by the fetch_analyze node from the
        full transcript. If any alert's severity is critical (including
        escalated ones), route to confirm; otherwise go straight to notify.
        """
        alerts = state.get("pending_alerts", [])
        if any(a.get("severity") == "critical" for a in alerts):
            return "confirm"
        return "notify"

    @staticmethod
    def _all_created_alerts(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Extract ALL create_alert tool calls from the transcript.

        Merges each call's args with its tool response, so every alert
        carries the REAL alert_id from the DB and the correct severity
        (escalated alerts get their DB-level severity, not the stale
        LLM-supplied one).
        """
        alerts: list[dict[str, Any]] = []
        pending_args: dict[str, Any] | None = None
        for msg in messages:
            if msg.get("role") == "assistant":
                for call in msg.get("tool_calls") or []:
                    if call["function"]["name"] == "create_alert":
                        try:
                            args = json.loads(call["function"]["arguments"] or "{}")
                        except json.JSONDecodeError:
                            continue
                        if args:
                            pending_args = args
            elif msg.get("role") == "tool" and pending_args is not None:
                try:
                    result = json.loads(msg.get("content") or "{}")
                except json.JSONDecodeError:
                    result = {}
                if isinstance(result, dict) and "alert_id" in result:
                    alert = dict(pending_args)
                    alert["alert_id"] = result.get("alert_id")
                    alert["suppressed"] = result.get("suppressed", False)
                    alert["escalated"] = result.get("escalated", False)
                    # Sync severity when escalated in the DB
                    if result.get("escalated") and "current_severity" in result:
                        alert["severity"] = result["current_severity"]
                    alerts.append(alert)
                    pending_args = None
        return alerts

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
                # LLM finished; its final content is the report. Collect ALL
                # created alerts so the routing gate can check every one.
                return {
                    "messages": messages,
                    "final_answer": message.content or "(agent returned empty answer)",
                    "pending_alerts": self._all_created_alerts(messages),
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

    def _node_explain(self, state: AgentState) -> AgentState:
        """Attach a facts+inference explanation to every alert being pushed.

        Best-effort by design: a function-calling-free LLM call that can only
        produce display text. Any failure degrades to "no explanation" and
        never blocks the alert itself.
        """
        if not config.EXPLAIN_ENABLED:
            return {}
        alerts = state.get("pending_alerts", [])
        if not alerts:
            return {}

        # Pure dedup alerts are skipped by _node_notify, so explaining them is waste.
        targets = [
            alert
            for alert in alerts
            if isinstance(alert, dict)
            and not (alert.get("suppressed") and not alert.get("escalated"))
        ]
        if not targets:
            return {"explanations": {}}

        messages = state.get("messages", [])
        provider = None
        try:
            provider = explain_search.get_search_provider()
        except Exception as e:  # noqa: BLE001 - search is optional
            print(
                f"[explain] search provider unavailable: "
                f"{type(e).__name__}: {e}",
                file=sys.stderr,
            )

        explanations: dict[int, dict[str, Any]] = {}
        for alert in targets:
            alert_id = alert.get("alert_id")
            try:
                evidence = explain_signals.collect_evidence(
                    alert.get("product_id", ""), messages
                )
                if not evidence:
                    continue
                explanation = explain_generator.generate_explanation(
                    alert=alert,
                    evidence=evidence,
                    client=self.client,
                    model=self.model,
                    search_provider=provider,
                )
            except Exception as e:  # noqa: BLE001 - never block the alert
                print(
                    f"[explain] skipped for {alert.get('product_id')}: "
                    f"{type(e).__name__}: {e}",
                    file=sys.stderr,
                )
                continue

            alert["explanation"] = explanation
            if isinstance(alert_id, int):
                explanations[alert_id] = explanation
                try:
                    get_db().upsert_alert_explanation(
                        alert_id=alert_id, **explanation
                    )
                except Exception as e:  # noqa: BLE001 - display must still work
                    print(
                        f"[explain] persist failed for #{alert_id}: {e}",
                        file=sys.stderr,
                    )
        return {"pending_alerts": alerts, "explanations": explanations}

    def _node_confirm(self, state: AgentState) -> AgentState:
        """HITL gate: pause and ask the human (only reached for critical).

        interrupt() suspends the graph with all critical alerts so the
        human sees the full picture. The resume value arrives as the
        return of the next invoke with Command(resume=...).
        """
        alerts = state.get("pending_alerts", [])
        critical = [a for a in alerts if a.get("severity") == "critical"]
        decision = interrupt(critical)  # True (approved) / False (rejected)
        return {"approval": "approved" if decision else "rejected"}

    def _node_notify(self, state: AgentState) -> AgentState:
        """Deliver alerts via webhook (or record a rejection).

        Suppressed non-escalated alerts are skipped (already notified).
        Escalated alerts are always notified even when suppressed.
        """
        alerts = state.get("pending_alerts", [])
        if not alerts:
            return {}

        if state.get("approval") == "rejected":
            ids = ", ".join(f"#{a.get('alert_id', '?')}" for a in alerts)
            return {
                "final_answer": (
                    f"告警 {ids} 已创建，但被人工拒绝发送通知。"
                )
            }

        for alert in alerts:
            # Skip suppressed alerts that were NOT escalated — already
            # notified when the original alert was created.
            if alert.get("suppressed") and not alert.get("escalated"):
                continue
            self._notify(alert)
        return {}

    def _node_report(self, state: AgentState) -> AgentState:
        """Final report is the LLM's last message content."""
        return state

    # --- helpers ----------------------------------------------------------

    def _notify(self, alert: dict[str, Any]) -> None:
        """Deliver the alert via the configured channels.

        Builds a structured message with alert_id, severity, detail, and
        escalation flags. Logs every send attempt to the notification_logs
        table for audit and troubleshooting.
        """
        from datetime import datetime

        from tools.helpers import get_db

        parts = [
            "🚨 竞品监控告警",
            f"产品: {alert.get('product_id', '未知')}",
            f"级别: {alert.get('severity', '未知')}",
            f"详情: {alert.get('detail', '')}",
            f"告警ID: #{alert.get('alert_id', '?')}",
        ]
        if alert.get("escalated"):
            parts.append("⚠️ [升级] 同类告警重复出现，已自动升级")
        if alert.get("suppressed"):
            parts.append("📋 此告警在去重窗口内已有记录")
        block = explain_render.render_explanation(alert.get("explanation"))
        if block:
            parts.append("")
            parts.append(block)
        parts.append(f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        message = "\n".join(parts)

        result = notifier_tools.send_webhook_alert(message, format="rich")

        # Log each channel's result to DB
        db = get_db()
        for r in result.get("results", []):
            db.insert_notification_log(
                alert_id=alert.get("alert_id"),
                product_id=alert.get("product_id", ""),
                channel=r.get("channel", "webhook"),
                success=r.get("sent", False),
                error=r.get("error"),
                message=message,
            )

        # Fallback to console if all webhook channels failed
        if not any(r.get("sent") for r in result.get("results", [])):
            notifier_tools.send_console_alert(message)
            db.insert_notification_log(
                alert_id=alert.get("alert_id"),
                product_id=alert.get("product_id", ""),
                channel="console",
                success=True,
                message=message,
            )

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

    def run(
        self, user_message: str, product_id: str | None = None
    ) -> tuple[str, list[dict[str, Any]]]:
        """Start (or resume) a pipeline run.

        Args:
            user_message: the task for the agent. A paused run must be
                continued through resume(), never by invoking run() again.
            product_id: monitored product covered by this run, when known.

        Returns:
            (final_answer, pending_alerts) — pending_alerts is the list of
            critical alerts when the run paused at the HITL gate; empty
            list when the run completed without pausing.
        """
        thread = self._thread_id(user_message)
        self._last_message = user_message
        self._product_id = product_id
        config_dict = {"configurable": {"thread_id": thread}}
        start = time.monotonic()
        graph = self._ensure_graph()
        try:
            result = graph.invoke(
                {"user_message": user_message}, config=config_dict
            )
        except Exception as e:
            # Failed run — record the failure signal, then re-raise.
            self._record_eval(
                task=user_message,
                success=False,
                latency_ms=int((time.monotonic() - start) * 1000),
                error=str(e),
                product_id=product_id,
            )
            raise
        latency_ms = int((time.monotonic() - start) * 1000)

        checkpoint = self.graph.get_state(config_dict)
        interrupted = bool(checkpoint and checkpoint.next)
        if not interrupted:
            # Completed without a pause — record the eval signal now.
            self._record_eval(
                task=user_message,
                success=True,
                latency_ms=latency_ms,
                messages=result.get("messages") or [],
                product_id=product_id,
            )
        alerts = result.get("pending_alerts", [])
        pending = [a for a in alerts if a.get("severity") == "critical"] if interrupted else []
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
            product_id=getattr(self, "_product_id", None),
            messages=result.get("messages") or [],
        )
        return result.get("final_answer", "")

    def _record_eval(
        self,
        task: str,
        success: bool,
        latency_ms: int,
        error: str | None = None,
        messages: list[dict[str, Any]] | None = None,
        product_id: str | None = None,
    ) -> None:
        """Record one completed run for success-rate evaluation."""
        collection_ok, error_summary = _collection_outcome(messages or [])
        eval_tools.record_run(
            task=task[:200],
            success=success,
            error=error,
            tool_calls=0,  # tool count tracked in _node_fetch_analyze
            latency_ms=latency_ms,
            product_id=product_id,
            collection_ok=collection_ok,
            error_summary=error_summary,
        )

    @staticmethod
    def _thread_id(user_message: str) -> str:
        """Stable per-task thread id — one checkpoint per task message."""
        import hashlib

        return THREAD_PREFIX + hashlib.md5(user_message.encode()).hexdigest()[:12]
