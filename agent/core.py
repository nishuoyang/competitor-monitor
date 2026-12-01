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
import logging
import sys
import time
import types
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

logger = logging.getLogger(__name__)

MAX_STEPS = 15  # ReAct iterations per run, hard cap to bound cost
# 本地小模型偶尔把 function_call 渲染成纯文本 JSON（而非真正的 tool_calls
# 字段）。连续恢复上限，避免模型反复输出文本化调用耗尽步数。
MAX_TEXT_CALL_RECOVERIES = 3

THREAD_ID = "monitor-run"  # legacy constant, kept for external references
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
    decision_map: dict[str, str]  # P1-2: alert_id -> approve|reject (per-alert verdicts)
    max_steps_exhausted: int  # P1-3: 1 when the ReAct cap was hit
    cancelled: int  # 1 when a cooperative cancel stopped the ReAct loop
    final_answer: str


# P1-4: 单一能力边界注册表。兼容层保留 _TOOL_FUNCTIONS 这个名字
# （既有测试与文档引用它），但内容由注册表派生，不再是第二份手写分发表。
# 通知工具在注册表里被结构性地标为 llm_visible=False，永远不进这张表。
_REGISTRY = None


def _registry():
    global _REGISTRY
    if _REGISTRY is None:
        from tools.tool_registry import default_registry

        _REGISTRY = default_registry()
    return _REGISTRY


_TOOL_FUNCTIONS: dict[str, Callable[..., Any]] = _registry().handlers()

_COLLECT_TOOL_PREFIX = "collect_"
_ERROR_SUMMARY_MAX = 500


def _accumulate_usage(response: Any, metrics: dict[str, int]) -> None:
    """P2-1: record real token usage when the provider reports it.

    Fake/offline clients omit ``usage`` entirely, which correctly counts as
    zero instead of a fabricated number.
    """
    usage = getattr(response, "usage", None)
    if usage is None:
        return

    def value(name: str) -> int:
        raw = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, 0)
        return int(raw or 0)

    metrics["prompt_tokens"] += value("prompt_tokens")
    metrics["completion_tokens"] += value("completion_tokens")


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
    """LLM-visible schemas come from the single ToolRegistry (P1-4).

    notify tools are registered with llm_visible=False, so they are excluded
    structurally — not by remembering to omit a module from a tuple.
    """
    return _registry().llm_specs()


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
        source: str = "cli",
    ) -> None:
        if not config.OPENAI_API_KEY:
            raise AgentError(
                "OPENAI_API_KEY is not set. Copy .env.example to .env and fill it in."
            )
        self.model = model or config.OPENAI_MODEL
        # 入口来源（cli|web|api|scheduler），只用于记录，不参与任何判定。
        self.source = source
        # 协作式取消回调，由 TaskRunner 注入；None 表示不可取消（CLI / Web）。
        self._cancel_check: Callable[[], bool] | None = None
        self.client = OpenAI(
            api_key=config.OPENAI_API_KEY,
            base_url=config.OPENAI_BASE_URL,
            timeout=config.LLM_TIMEOUT_SECONDS,
            max_retries=config.LLM_MAX_RETRIES,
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
        # P1-3: key by tool_call_id, not by "the last call seen". Parallel or
        # out-of-order tool responses can no longer pair the wrong args.
        pending: dict[str, dict[str, Any]] = {}
        for msg in messages:
            if msg.get("role") == "assistant":
                for call in msg.get("tool_calls") or []:
                    function = call.get("function") or {}
                    if function.get("name") != "create_alert":
                        continue
                    try:
                        args = json.loads(function.get("arguments") or "{}")
                    except json.JSONDecodeError:
                        continue
                    if args and call.get("id"):
                        pending[call["id"]] = args
            elif msg.get("role") == "tool":
                call_id = msg.get("tool_call_id")
                args = pending.pop(call_id, None)
                if args is None:
                    continue
                try:
                    result = json.loads(msg.get("content") or "{}")
                except json.JSONDecodeError:
                    result = {}
                if isinstance(result, dict) and "alert_id" in result:
                    alert = dict(args)
                    alert["alert_id"] = result.get("alert_id")
                    alert["suppressed"] = result.get("suppressed", False)
                    alert["escalated"] = result.get("escalated", False)
                    # P1-5: only the first escalation is re-notified.
                    # Older transcript shapes without should_notify fall back
                    # to the legacy "escalated means notify" behaviour.
                    alert["should_notify"] = result.get(
                        "should_notify", result.get("escalated", False)
                    )
                    if result.get("escalated") and "current_severity" in result:
                        alert["severity"] = result["current_severity"]
                    alerts.append(alert)
        return alerts

    @staticmethod
    def _parse_text_function_call(content: str | None) -> dict[str, Any] | None:
        """识别模型把 function_call 当纯文本返回的情况。

        有些本地小模型（如 qwen3.5:4b）偶发把工具调用渲染成 JSON 文本放进
        ``message.content``，而不是填 ``message.tool_calls``。若直接当最终答案，
        巡检就空跑了。这里做严格解析：只接受带 ``type=function_call`` 且 name
        是已注册工具名、arguments 是 dict 的对象，避免把普通报告文本误判成调用。

        Returns:
            {"name": str, "arguments": dict} 或 None（不是文本化调用时）。
        """
        if not content:
            return None
        text = content.strip()
        if not (text.startswith("{") and text.endswith("}")):
            return None
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict):
            return None
        if data.get("type") != "function_call":
            return None
        name = data.get("name")
        if name not in _registry().llm_visible_names():
            return None
        arguments = data.get("arguments", data.get("parameters", {}))
        if not isinstance(arguments, dict):
            return None
        return {"name": name, "arguments": arguments}

    # --- nodes ------------------------------------------------------------

    def _node_fetch_analyze(self, state: AgentState) -> AgentState:
        """ReAct loop: LLM collects data, compares against baseline and
        creates alerts. Notifications are NOT sent here (see module doc).
        """
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": state["user_message"]},
        ]

        metrics = getattr(self, "_run_metrics", None)
        cancel_check = getattr(self, "_cancel_check", None)
        text_call_recoveries = 0
        for _ in range(MAX_STEPS):
            # 协作式取消：只在工具调用边界检查，不打断正在进行的调用。
            if cancel_check is not None and cancel_check():
                logger.info(
                    "run cancelled run_id=%s; stopping before the next step",
                    getattr(self, "run_id", None),
                )
                return {
                    "messages": messages,
                    "final_answer": (
                        "巡检已取消（协作式取消：不再采集、不发送通知、不生成报告）"
                    ),
                    # 已创建的告警留在库里作为事实，但不再进入 notify 分支
                    "pending_alerts": [],
                    "max_steps_exhausted": 0,
                    "cancelled": 1,
                }
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                tools=getattr(self, "tools", None) or _build_tools(),
                max_tokens=config.OPENAI_MAX_TOKENS,
            )
            if metrics is not None:
                _accumulate_usage(response, metrics)
            message = response.choices[0].message
            tool_calls = message.tool_calls
            recovered = None

            if not tool_calls:
                # 本地小模型偶发把 function_call 渲染成 JSON 文本（见
                # _parse_text_function_call）。严格识别后转成真正的工具调用，
                # 避免一次巡检空跑。超过上限仍按最终答案收尾，防止死循环。
                recovered = self._parse_text_function_call(message.content)
                if recovered and text_call_recoveries < MAX_TEXT_CALL_RECOVERIES:
                    text_call_recoveries += 1
                    logger.warning(
                        "recovered text function_call as tool call run_id=%s tool=%s "
                        "(recovery %d/%d)",
                        getattr(self, "run_id", None), recovered["name"],
                        text_call_recoveries, MAX_TEXT_CALL_RECOVERIES,
                    )
                    tool_calls = [
                        types.SimpleNamespace(
                            id=f"recovered-{text_call_recoveries}",
                            function=types.SimpleNamespace(
                                name=recovered["name"],
                                arguments=json.dumps(recovered["arguments"]),
                            ),
                        )
                    ]
                    # 用一条占位 assistant 消息承载恢复出的调用，保证
                    # _all_created_alerts / _collection_outcome 能从 transcript
                    # 正常配对 tool_call_id。
                    messages.append({
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": f"recovered-{text_call_recoveries}",
                            "type": "function",
                            "function": {
                                "name": recovered["name"],
                                "arguments": json.dumps(recovered["arguments"]),
                            },
                        }],
                    })
                else:
                    # LLM finished; its final content is the report. Collect ALL
                    # created alerts so the routing gate can check every one.
                    return {
                        "messages": messages,
                        "final_answer": message.content or "(agent returned empty answer)",
                        "pending_alerts": self._all_created_alerts(messages),
                        "max_steps_exhausted": 0,
                    }

            if not recovered:
                messages.append(message.model_dump())
            for call in tool_calls:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": self._dispatch(call),
                    }
                )
                if metrics is not None:
                    metrics["tool_calls"] += 1

        # P1-3: exhausted steps is NOT a black hole. The alerts already in
        # the DB still have to flow through notify/report; the run is marked
        # failed afterwards so the anomaly is observable instead of silent.
        logger.warning("ReAct hit MAX_STEPS=%d; finalizing with collected alerts", MAX_STEPS)
        return {
            "messages": messages,
            "final_answer": (
                f"（ReAct 达到 MAX_STEPS={MAX_STEPS} 上限，已按已采集结果收尾，"
                "告警与报告仍按原路径处理）"
            ),
            "pending_alerts": self._all_created_alerts(messages),
            "max_steps_exhausted": 1,
        }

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
        decision = interrupt(critical)  # bool (legacy) or structured dict (P1-2)
        if isinstance(decision, dict):
            batch = "approved" if decision.get("decision", "approve") != "reject" else "rejected"
            raw = decision.get("alert_decisions") or {}
            decision_map = {
                str(k): ("approve" if str(v) == "approve" else "reject")
                for k, v in raw.items()
            }
            return {"approval": batch, "decision_map": decision_map}
        return {"approval": "approved" if decision else "rejected"}

    def _node_notify(self, state: AgentState) -> AgentState:
        """Deliver alerts via webhook (or record a rejection).

        Suppressed non-escalated alerts are skipped (already notified).
        Escalated alerts are always notified even when suppressed.
        """
        alerts = state.get("pending_alerts", [])
        if not alerts:
            return {}

        approval = state.get("approval")
        decision_map = state.get("decision_map") or {}
        skipped: list[str] = []
        sent = 0
        for alert in alerts:
            # P1-5: a pure dedup is skipped; only the FIRST escalation is
            # re-notified. Older transcript shapes fall back to `escalated`.
            should_notify = alert.get("should_notify")
            if should_notify is None:
                should_notify = alert.get("escalated", False)
            if alert.get("suppressed") and not should_notify:
                continue

            # P1-2: verdict is resolved PER ALERT. An explicit decision wins;
            # otherwise only critical alerts inherit the batch rejection.
            # warning/info are never blocked by a rejected critical in the
            # same batch (they never went through the HITL gate at all).
            explicit = decision_map.get(str(alert.get("alert_id")))
            if explicit:
                verdict = explicit
            elif alert.get("severity") == "critical":
                verdict = "reject" if approval == "rejected" else "approve"
            else:
                verdict = "approve"

            if verdict != "approve":
                skipped.append(f"#{alert.get('alert_id', '?')}")
                continue
            self._notify(alert)
            sent += 1

        if skipped:
            return {
                "final_answer": (
                    f"告警 {', '.join(skipped)} 已创建，但被人工拒绝发送通知；"
                    f"同批其余 {sent} 条已按原路径处理。"
                )
            }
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

        # P1-4: capability boundary (visibility / side effects / data marks)
        # is enforced by the registry, not by a local whitelist.
        registry = _registry()
        result = registry.dispatch(name, args, run_id=getattr(self, "_run_id", None))
        return json.dumps(result, ensure_ascii=False, default=str)

    # --- public API -------------------------------------------------------

    def run(
        self,
        user_message: str,
        product_id: str | None = None,
        *,
        run_id: str | None = None,
        thread_id: str | None = None,
        source: str | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """Start (or resume) a pipeline run.

        Args:
            user_message: the task for the agent. A paused run must be
                continued through resume(), never by invoking run() again.
            product_id: monitored product covered by this run, when known.
            run_id / thread_id: 服务 API 预创建 run 行后传入，保证「提交即有一个
                可查询的 run_id」。省略时自行生成（CLI / Web 兼容路径）。
            source: 入口来源（cli|web|api|scheduler），省略时取实例属性。
            cancel_check: 协作式取消回调，每个 ReAct 迭代前调用一次；返回 True
                时停止采集，不发送通知、不生成报告，状态记 cancelled。

        Returns:
            (final_answer, pending_alerts) — pending_alerts is the list of
            critical alerts when the run paused at the HITL gate; empty
            list when the run completed without pausing.
        """
        from tools.helpers import get_db
        from tools.run_context import new_run_id, thread_id_for

        # P1-3: one explicit run identity + one checkpoint thread per check.
        # Never derive the thread from the task text: scheduled tasks repeat
        # the same message every round.
        resolved_run_id = run_id or new_run_id()
        thread = thread_id or thread_id_for(resolved_run_id)
        self.run_id = resolved_run_id
        self.thread_id = thread
        self._cancel_check = cancel_check
        self._last_message = user_message
        self._product_id = product_id
        self._run_metrics = {
            "tool_calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
        }
        self.tools = getattr(self, "tools", None) or _build_tools()

        db = get_db()
        try:
            db.start_agent_run(
                run_id=resolved_run_id, thread_id=thread, task=user_message,
                product_id=product_id,
                # 测试里的 Agent 由 __new__ 构造（绕过 __init__），取默认值兜底
                source=source or getattr(self, "source", "cli"),
            )
        except Exception as exc:  # noqa: BLE001 — metrics must not break a run
            logger.warning("agent_runs start record failed: %s", exc)

        config_dict = {"configurable": {"thread_id": thread}}
        start = time.monotonic()
        graph = self._ensure_graph()
        try:
            result = graph.invoke(
                {"user_message": user_message}, config=config_dict
            )
        except Exception as e:
            latency_ms = int((time.monotonic() - start) * 1000)
            self._record_eval(
                task=user_message, success=False, latency_ms=latency_ms,
                error=str(e), product_id=product_id,
            )
            try:
                db.update_agent_run(resolved_run_id, status="failed", error=str(e),
                                    latency_ms=latency_ms, **self._metric_fields())
            except Exception as exc:  # noqa: BLE001
                logger.warning("agent_runs failure update failed: %s", exc)
            raise
        latency_ms = int((time.monotonic() - start) * 1000)

        checkpoint = self.graph.get_state(config_dict)
        interrupted = bool(checkpoint and checkpoint.next)
        cancelled = bool(int(result.get("cancelled") or 0))
        exhausted = int(result.get("max_steps_exhausted") or 0)
        error = "MAX_STEPS exhausted" if exhausted else None
        if not interrupted and not cancelled:
            # Completed without a pause — record the eval signal now.
            # 取消是用户主动行为，不算管道失败，也不进成功率统计。
            self._record_eval(
                task=user_message, success=not exhausted,
                latency_ms=latency_ms, error=error,
                messages=result.get("messages") or [], product_id=product_id,
            )
        if cancelled:
            status = "cancelled"
        elif interrupted:
            status = "paused"
        elif exhausted:
            status = "failed"
        else:
            status = "done"
        try:
            db.update_agent_run(
                resolved_run_id, status=status, latency_ms=latency_ms,
                max_steps_exhausted=exhausted, error=error,
                **self._metric_fields(),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("agent_runs update failed: %s", exc)
        logger.info(
            "run_complete run_id=%s status=%s tool_calls=%d "
            "prompt_tokens=%d completion_tokens=%d latency_ms=%d",
            resolved_run_id, status, self._run_metrics["tool_calls"],
            self._run_metrics["prompt_tokens"],
            self._run_metrics["completion_tokens"], latency_ms,
        )
        alerts = result.get("pending_alerts", [])
        pending = [a for a in alerts if a.get("severity") == "critical"] if interrupted else []
        return result.get("final_answer", ""), pending

    def _metric_fields(self) -> dict[str, int]:
        metrics = getattr(self, "_run_metrics", {}) or {}
        return {
            "tool_calls": int(metrics.get("tool_calls", 0)),
            "prompt_tokens": int(metrics.get("prompt_tokens", 0)),
            "completion_tokens": int(metrics.get("completion_tokens", 0)),
        }

    def resume(
        self,
        decision: bool | dict[str, Any],
        *,
        thread_id: str | None = None,
        task: str | None = None,
    ) -> str:
        """Resume a paused run with the human's decision.

        Args:
            decision: bool (legacy: True approves everything) or a structured
                ``{"decision": "approve"|"reject", "alert_decisions": {...}}``
                payload for per-alert verdicts (P1-2).
            thread_id: explicit checkpoint key. Required when resuming after
                a process restart — the new Agent instance has no
                ``_last_message`` bound to the original run.
            task: original task message, used for the eval record on a
                restored run.

        Returns:
            The final answer of the completed run.
        """
        message = task if task is not None else getattr(self, "_last_message", "")
        # P1-3: prefer the thread created by run(); the old message hash is
        # only a fallback for externally constructed Agent instances.
        thread = (
            thread_id
            or getattr(self, "thread_id", None)
            or self._thread_id(message)
        )
        start = time.monotonic()
        result = self._ensure_graph().invoke(
            Command(resume=decision),
            config={"configurable": {"thread_id": thread}},
        )
        latency_ms = int((time.monotonic() - start) * 1000)
        # The run completed (or paused again): record the evaluation signal.
        self._record_eval(
            task=message or thread,
            success=True,
            latency_ms=latency_ms,
            product_id=getattr(self, "_product_id", None),
            messages=result.get("messages") or [],
        )
        run_id = getattr(self, "run_id", None)
        if run_id:
            approved = (
                decision.get("decision", "approve") == "approve"
                if isinstance(decision, dict) else bool(decision)
            )
            try:
                db = get_db()
                current = db.get_agent_run(run_id) or {}
                if current.get("status") == "cancelled":
                    # 取消是终态。超时循环与取消可能同时发生，这里让取消赢：
                    # 图仍会走完收尾，但状态不再被 resume 覆盖。
                    logger.info("run %s already cancelled; status kept", run_id)
                else:
                    db.update_agent_run(
                        run_id, status="approved" if approved else "rejected",
                        latency_ms=latency_ms,
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("agent_runs resume update failed: %s", exc)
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
        """Record one completed run for success-rate evaluation (P2-1).

        tool_calls / token usage are read from the counters accumulated in
        _node_fetch_analyze — no longer hardcoded to zero.
        """
        collection_ok, error_summary = _collection_outcome(messages or [])
        metrics = self._metric_fields()
        eval_tools.record_run(
            task=task[:200],
            success=success,
            error=error,
            tool_calls=metrics["tool_calls"],
            latency_ms=latency_ms,
            product_id=product_id,
            collection_ok=collection_ok,
            error_summary=error_summary,
            run_id=getattr(self, "run_id", None),
            prompt_tokens=metrics["prompt_tokens"],
            completion_tokens=metrics["completion_tokens"],
        )

    @staticmethod
    def _thread_id(user_message: str) -> str:
        """Stable per-task thread id — one checkpoint per task message."""
        import hashlib

        return THREAD_PREFIX + hashlib.md5(user_message.encode()).hexdigest()[:12]
