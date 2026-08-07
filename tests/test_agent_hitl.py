"""Agent + langgraph HITL tests.

Runs the REAL graph with a scripted fake OpenAI client, so interrupt /
resume / routing behavior is tested end-to-end without network or API
costs.
"""

from __future__ import annotations

import json
import types

import pytest

from agent.core import Agent


class ScriptedClient:
    """Fake OpenAI client replaying a fixed script of tool calls."""

    def __init__(self, alert_args: dict | None):
        self.alert_args = alert_args
        self.script = []
        if alert_args:
            self.script.append({"name": "create_alert", "args": alert_args})

    class _Completions:
        def __init__(self, owner: "ScriptedClient"):
            self.owner = owner

        def create(self, **kwargs):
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


def build_agent(alert_args: dict | None) -> Agent:
    """Real Agent graph, but with the scripted client (no API key needed)."""
    agent = Agent.__new__(Agent)
    agent.model = "fake"
    agent.tools = []
    agent.client = ScriptedClient(alert_args)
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
        {"product_id": "ecommerce:H1", "severity": "critical",
         "detail": "价格暴跌", "alert_type": "price_drop"}
    )
    answer, pending = agent.run("检查 H1")
    assert pending is not None
    assert pending["severity"] == "critical"
    # Run is not finished — no eval record yet
    assert tmp_db.eval_summary(7)["total_runs"] == 0


def test_critical_approve_sends(no_webhook, tmp_db):
    agent = build_agent(
        {"product_id": "ecommerce:H1", "severity": "critical",
         "detail": "价格暴跌", "alert_type": "price_drop"}
    )
    agent.run("检查 H1")
    answer = agent.resume(True)
    assert "完成" in answer
    # eval recorded after resume
    assert tmp_db.eval_summary(7)["total_runs"] == 1
    assert tmp_db.eval_summary(7)["success_runs"] == 1


def test_critical_reject_records(no_webhook, tmp_db):
    agent = build_agent(
        {"product_id": "ecommerce:H1", "severity": "critical",
         "detail": "价格暴跌", "alert_type": "price_drop"}
    )
    agent.run("检查 H1")
    answer = agent.resume(False)
    assert "拒绝" in answer
    assert tmp_db.eval_summary(7)["total_runs"] == 1


def test_warning_does_not_pause(no_webhook, tmp_db):
    agent = build_agent(
        {"product_id": "ecommerce:H1", "severity": "warning",
         "detail": "价格小跌", "alert_type": "price_drop"}
    )
    answer, pending = agent.run("检查 H1")
    assert pending is None  # no interrupt
    assert "完成" in answer
    # alert was created in DB
    rows = tmp_db.execute("SELECT * FROM alerts")
    assert len(rows) == 1
    assert rows[0]["severity"] == "warning"


def test_no_alert_routes_through(no_webhook, tmp_db):
    agent = build_agent(None)  # no create_alert call
    answer, pending = agent.run("检查 H1")
    assert pending is None
    assert "完成" in answer
    assert len(tmp_db.execute("SELECT * FROM alerts")) == 0


def test_pending_alert_carries_real_alert_id(no_webhook, tmp_db):
    """pending_alert must merge the create_alert RESPONSE (real DB id),
    not just the LLM's args."""
    from agent.core import Agent

    alert = Agent._last_created_alert(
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
    assert alert["alert_id"] == 42
    assert alert["suppressed"] is False
