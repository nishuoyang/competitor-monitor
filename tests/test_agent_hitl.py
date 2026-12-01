"""Agent + langgraph HITL 测试。

用脚本化的假 OpenAI 客户端运行真实图，从而在无网络、
零 API 成本的情况下端到端测试 interrupt / resume / 路由行为。
"""

from __future__ import annotations

import json
import types

import pytest

from agent.core import Agent


class ScriptedClient:
    """Fake OpenAI client replaying a fixed script of tool calls.

    Calls that carry ``tools=`` are ReAct steps and consume ``script``;
    calls without ``tools`` are explanation calls and consume
    ``explain_responses``.
    """

    def __init__(
        self,
        alert_args_list: list[dict] | None,
        explain_responses: list[str] | None = None,
    ):
        self.script = []
        for args in (alert_args_list or []):
            self.script.append({"name": "create_alert", "args": args})
        self.explain_responses = list(explain_responses or [])
        self.calls = []

    class _Completions:
        def __init__(self, owner: "ScriptedClient"):
            self.owner = owner

        def create(self, **kwargs):
            self.owner.calls.append(kwargs)
            if "tools" not in kwargs:
                content = (
                    self.owner.explain_responses.pop(0)
                    if self.owner.explain_responses
                    else '{"facts": [], "inference": "", "search_query": ""}'
                )
                msg = types.SimpleNamespace(
                    tool_calls=None,
                    content=content,
                    model_dump=lambda: {
                        "role": "assistant",
                        "content": content,
                        "tool_calls": None,
                    },
                )
                return types.SimpleNamespace(
                    choices=[types.SimpleNamespace(message=msg)]
                )
            if self.owner.script:
                call = self.owner.script.pop(0)
                msg = types.SimpleNamespace(
                    tool_calls=[
                        types.SimpleNamespace(
                            id="c1",
                            function=types.SimpleNamespace(
                                name=call["name"], arguments=json.dumps(call["args"])
                            ),
                        )
                    ],
                    model_dump=lambda call=call: {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "c1",
                                "type": "function",
                                "function": {
                                    "name": call["name"],
                                    "arguments": json.dumps(call["args"]),
                                },
                            }
                        ],
                    },
                )
            else:
                msg = types.SimpleNamespace(
                    tool_calls=None,
                    content="【检查报告】完成",
                    model_dump=lambda: {
                        "role": "assistant",
                        "content": "【检查报告】完成",
                        "tool_calls": None,
                    },
                )
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])

    @property
    def chat(self) -> types.SimpleNamespace:
        return types.SimpleNamespace(completions=self._Completions(self))


def build_agent(
    alert_args_list: list[dict] | None,
    explain_responses: list[str] | None = None,
) -> Agent:
    """Real Agent graph, but with the scripted client (no API key needed)."""
    agent = Agent.__new__(Agent)
    agent.model = "fake"
    agent.tools = []
    agent.client = ScriptedClient(alert_args_list, explain_responses)
    agent.approval_provider = None
    agent.graph = None  # lazy: compiled on first run with the current DB
    return agent


@pytest.fixture
def no_webhook(monkeypatch):
    """Don't hit real webhooks during notify node."""
    monkeypatch.setattr(
        "tools.notifier.config.FLYBOOK_WEBHOOK_URL", ""
    )
    monkeypatch.setattr(
        "tools.notifier.config.DINGTALK_WEBHOOK_URL", ""
    )


def test_critical_pauses(no_webhook, tmp_db):
    agent = build_agent(
        [{"product_id": "ecommerce:H1", "severity": "critical",
          "detail": "价格暴跌", "alert_type": "price_drop"}]
    )
    answer, pending_alerts = agent.run("检查 H1")
    assert pending_alerts
    assert pending_alerts[0]["severity"] == "critical"
    # Run is not finished — no eval record yet
    assert tmp_db.eval_summary(7)["total_runs"] == 0


def test_critical_approve_sends(no_webhook, tmp_db):
    agent = build_agent(
        [{"product_id": "ecommerce:H1", "severity": "critical",
          "detail": "价格暴跌", "alert_type": "price_drop"}]
    )
    agent.run("检查 H1")
    answer = agent.resume(True)
    assert "完成" in answer
    # eval recorded after resume
    assert tmp_db.eval_summary(7)["total_runs"] == 1
    assert tmp_db.eval_summary(7)["success_runs"] == 1


def test_critical_reject_records(no_webhook, tmp_db):
    agent = build_agent(
        [{"product_id": "ecommerce:H1", "severity": "critical",
          "detail": "价格暴跌", "alert_type": "price_drop"}]
    )
    agent.run("检查 H1")
    answer = agent.resume(False)
    assert "拒绝" in answer
    assert tmp_db.eval_summary(7)["total_runs"] == 1


def test_warning_does_not_pause(no_webhook, tmp_db):
    agent = build_agent(
        [{"product_id": "ecommerce:H1", "severity": "warning",
          "detail": "价格小跌", "alert_type": "price_drop"}]
    )
    answer, pending_alerts = agent.run("检查 H1")
    assert not pending_alerts  # no interrupt
    assert "完成" in answer
    # alert was created in DB
    rows = tmp_db.execute("SELECT * FROM alerts")
    assert len(rows) == 1
    assert rows[0]["severity"] == "warning"


def test_no_alert_routes_through(no_webhook, tmp_db):
    agent = build_agent(None)  # no create_alert call
    answer, pending_alerts = agent.run("检查 H1")
    assert not pending_alerts
    assert "完成" in answer
    assert len(tmp_db.execute("SELECT * FROM alerts")) == 0


def test_runtime_error_does_not_auto_resume(tmp_db):
    class RuntimeErrorGraph:
        def __init__(self):
            self.calls = []

        def invoke(self, payload, config):
            self.calls.append(payload)
            if len(self.calls) == 1:
                raise RuntimeError("graph failed")
            return {"final_answer": "must not auto-resume"}

        def get_state(self, config):
            return None

    agent = Agent.__new__(Agent)
    agent.graph = RuntimeErrorGraph()

    with pytest.raises(RuntimeError, match="graph failed"):
        agent.run("检查 H1")

    assert len(agent.graph.calls) == 1
    summary = tmp_db.eval_summary(7)
    assert summary["total_runs"] == 1
    assert summary["success_runs"] == 0


def test_pending_alerts_carry_real_alert_ids(no_webhook, tmp_db):
    """pending_alerts must merge the create_alert RESPONSE (real DB id),
    not just the LLM's args."""
    from agent.core import Agent

    alerts = Agent._all_created_alerts(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "create_alert",
                            "arguments": json.dumps(
                                {"product_id": "p", "severity": "critical",
                                 "detail": "d", "alert_type": "t"}
                            ),
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "c1",
                "content": json.dumps(
                    {"alert_id": 42, "created": True, "suppressed": False,
                     "escalated": False}
                ),
            },
        ]
    )
    assert len(alerts) == 1
    assert alerts[0]["alert_id"] == 42
    assert alerts[0]["suppressed"] is False


def test_multiple_alerts_collected(no_webhook, tmp_db):
    """Multiple create_alert calls in one run should all be collected."""
    from agent.core import Agent

    alerts = Agent._all_created_alerts(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "create_alert",
                            "arguments": json.dumps(
                                {"product_id": "p1", "severity": "warning",
                                 "detail": "d1", "alert_type": "t1"}
                            ),
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "c1",
                "content": json.dumps(
                    {"alert_id": 10, "created": True, "suppressed": False,
                     "escalated": False}
                ),
            },
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c2",
                        "type": "function",
                        "function": {
                            "name": "create_alert",
                            "arguments": json.dumps(
                                {"product_id": "p2", "severity": "critical",
                                 "detail": "d2", "alert_type": "t2"}
                            ),
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "c2",
                "content": json.dumps(
                    {"alert_id": 11, "created": True, "suppressed": False,
                     "escalated": False}
                ),
            },
        ]
    )
    assert len(alerts) == 2
    assert alerts[0]["product_id"] == "p1"
    assert alerts[1]["product_id"] == "p2"
    assert alerts[1]["alert_id"] == 11


def test_escalated_severity_synced(no_webhook, tmp_db):
    """When create_alert escalates a warning to critical, the pending alert
    must reflect the DB-level severity so routing goes to HITL confirm."""
    from agent.core import Agent

    alerts = Agent._all_created_alerts(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "create_alert",
                            "arguments": json.dumps(
                                {"product_id": "p", "severity": "warning",
                                 "detail": "d", "alert_type": "t"}
                            ),
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "c1",
                "content": json.dumps(
                    {"alert_id": 5, "created": False, "suppressed": True,
                     "escalated": True, "current_severity": "critical"}
                ),
            },
        ]
    )
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "critical"  # synced from DB, not "warning"
    assert alerts[0]["escalated"] is True


def test_notifier_tools_invisible_to_llm():
    """P0-1 回归：通知工具不得出现在 LLM 可见的工具列表里。

    提示词约束是软约束——LLM 推理出"情况紧急，必须立刻通知团队"时，
    完全可能无视系统提示词直接调用通知工具，绕过 HITL 人工确认。
    唯一可靠的约束是让它根本看不到这些工具。
    """
    from agent.core import _build_tools

    names = {t["function"]["name"] for t in _build_tools()}
    assert "send_webhook_alert" not in names
    assert "send_console_alert" not in names


def test_notifier_tools_absent_from_dispatch_table():
    """P0-1 回归：通知工具同样不在 Function Calling 分发表里。

    双保险：工具列表管"LLM 看得到什么"，分发表管"调用进来能不能执行"。
    少任何一层，都可能被 LLM 的一次自说自话打穿。
    """
    from agent.core import _TOOL_FUNCTIONS

    assert "send_webhook_alert" not in _TOOL_FUNCTIONS
    assert "send_console_alert" not in _TOOL_FUNCTIONS


def test_llm_connection_error_marks_run_failed(tmp_db):
    """P2 回归：本地 Ollama 不可用时，run 必须落到 failed 并保留错误摘要。

    原来用 SDK 默认 read=600s/retries=2，本地卡死会占线程 30 分钟；
    现在显式 timeout/retries 快速失败，且失败路径必须可观测（不是停在 running）。
    """
    from tools.helpers import get_db

    class BrokenClient:
        class chat:
            class completions:
                @staticmethod
                def create(**_kwargs):
                    raise RuntimeError("Connection error: 本地模型服务不可达")

    agent = Agent.__new__(Agent)
    agent.model = "fake"
    agent.tools = []
    agent.client = BrokenClient()
    agent.approval_provider = None
    agent.graph = None
    agent.source = "cli"

    with pytest.raises(RuntimeError, match="本地模型服务不可达"):
        agent.run("测试本地服务不可用", run_id="run-llm-down")

    row = get_db().get_agent_run("run-llm-down")
    assert row is not None
    assert row["status"] == "failed"
    assert "本地模型服务不可达" in (row.get("error") or "")


class _TextCallClient:
    """按脚本返回 content（无 tool_calls），模拟本地模型的文本化 function_call。"""

    def __init__(self, contents: list[str]):
        self.contents = list(contents)
        self.calls = []

    class _Completions:
        def __init__(self, owner):
            self.owner = owner

        def create(self, **kwargs):
            self.owner.calls.append(kwargs)
            content = self.owner.contents.pop(0)
            msg = types.SimpleNamespace(
                tool_calls=None,
                content=content,
                model_dump=lambda c=content: {
                    "role": "assistant", "content": c, "tool_calls": None,
                },
            )
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])

    @property
    def chat(self):
        return types.SimpleNamespace(completions=self._Completions(self))


def _agent_with_client(client) -> Agent:
    agent = Agent.__new__(Agent)
    agent.model = "fake"
    agent.tools = []
    agent.client = client
    agent.approval_provider = None
    agent.graph = None
    agent.source = "cli"
    return agent


def test_text_function_call_is_recovered_and_executed(tmp_db):
    """本地小模型把 function_call 渲染成 JSON 文本时，必须转成真实工具调用。

    偶发实例：{"id": "...", "type": "function_call", "name": "list_products",
    "parameters": {...}} 出现在 content 里、tool_calls 为空。如果不兜底，
    ReAct 会把它当最终答案，整次巡检空跑（tool_calls=0）。
    """
    text_call = json.dumps({
        "id": "fc9e8b2a",
        "type": "function_call",
        "name": "list_products",
        "parameters": {"active_only": False},
    })
    client = _TextCallClient([text_call, "【检查报告】已完成，共 10 个产品。"])
    agent = _agent_with_client(client)

    answer, pending = agent.run("列出产品")

    assert "【检查报告】" in answer, "第二轮才是最终报告，不应返回第一轮的 JSON 文本"
    assert pending == []
    # 转发的 messages 里必须有恢复出的 tool_call 及其 tool 结果
    forwarded = client.calls[1]["messages"]
    recovered_calls = [
        c
        for m in forwarded
        if m.get("role") == "assistant"
        for c in (m.get("tool_calls") or [])
    ]
    assert any(c["function"]["name"] == "list_products" for c in recovered_calls)
    tool_results = [m for m in forwarded if m.get("role") == "tool"]
    assert tool_results, "恢复出的调用必须真正执行并产生工具结果"


def test_plain_report_text_is_not_mistaken_for_tool_call(tmp_db):
    """普通报告文本不得被误判成 function_call（解析必须严格）。"""
    report = "【检查报告】\n- 目标: x\n- 结论: OK"
    client = _TextCallClient([report])
    agent = _agent_with_client(client)

    answer, _ = agent.run("巡检")

    assert answer == report
    assert len(client.calls) == 1, "不应因误判而多跑一轮"


def test_text_call_recovery_has_hard_cap(tmp_db):
    """连续输出文本化调用时，恢复次数必须封顶，不能耗尽步数或死循环。"""
    text_call = json.dumps({
        "type": "function_call",
        "name": "list_products",
        "arguments": {},
    })
    # 全部返回文本化调用，共 MAX_STEPS 轮
    from agent.core import MAX_STEPS
    client = _TextCallClient([text_call] * MAX_STEPS)
    agent = _agent_with_client(client)

    answer, _ = agent.run("巡检")

    # 恢复上限 + MAX_STEPS 双重约束，最终以文本收尾而不是无限循环
    assert len(client.calls) <= MAX_STEPS
    assert answer == text_call, "超过恢复上限后应按最终答案收尾"
