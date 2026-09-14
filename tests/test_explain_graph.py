"""explain 节点行为测试（假 LLM，零网络）。"""

from __future__ import annotations

import json
import types


def _agent(explain_responses=None):
    from test_agent_hitl import build_agent

    return build_agent(
        [{"product_id": "ecommerce:H1", "severity": "warning",
          "detail": "价格小跌", "alert_type": "price_drop"}],
        explain_responses=explain_responses,
    )


def _github_messages(product_id="github:facebook/react"):
    return [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "collect_latest_release",
                        "arguments": json.dumps(
                            {"owner": "facebook", "repo": "react"}
                        ),
                    },
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "c1",
            "content": json.dumps({
                "product_id": product_id,
                "metric": "latest_version",
                "value": "v19.2.0",
                "extras": {
                    "release_notes": "修复登录问题",
                    "html_url": "https://github.com/facebook/react/releases/tag/v19.2.0",
                },
            }),
        },
    ]


def _state_with_alert(product_id="github:facebook/react", severity="warning"):
    return {
        "messages": _github_messages(product_id),
        "pending_alerts": [{
            "product_id": product_id,
            "severity": severity,
            "detail": "新版本发布",
            "alert_type": "version_upgrade",
            "alert_id": 42,
            "suppressed": False,
            "escalated": False,
        }],
    }


def test_no_alerts_makes_no_llm_call(tmp_db):
    agent = _agent()
    result = agent._node_explain({"messages": [], "pending_alerts": []})
    assert result == {}
    assert agent.client.calls == []


def test_ecommerce_alert_without_evidence_makes_no_llm_call(tmp_db):
    """电商告警没有本地证据 → 不调用 LLM，不生成解释。"""
    agent = _agent()
    state = {
        "messages": [],
        "pending_alerts": [{
            "product_id": "ecommerce:H1", "severity": "warning",
            "detail": "价格小跌", "alert_type": "price_drop", "alert_id": 1,
            "suppressed": False, "escalated": False,
        }],
    }
    result = agent._node_explain(state)
    assert agent.client.calls == []
    assert result["explanations"] == {}


def test_pure_duplicate_alert_is_skipped(tmp_db):
    agent = _agent()
    state = {
        "messages": [],
        "pending_alerts": [{
            "product_id": "github:facebook/react", "severity": "warning",
            "detail": "重复", "alert_type": "anomaly", "alert_id": 1,
            "suppressed": True, "escalated": False,
        }],
    }
    result = agent._node_explain(state)
    assert agent.client.calls == []
    assert result["explanations"] == {}


def test_escalated_duplicate_is_explained(tmp_db):
    """升级告警会重新推送，因此必须重新解释。"""
    payload = json.dumps({
        "facts": [{"text": "新版本修复了登录问题", "evidence_index": 0}],
        "inference": "常规修复版本",
        "search_query": "",
    })
    agent = _agent(explain_responses=[payload])
    state = _state_with_alert()
    state["pending_alerts"][0]["suppressed"] = True
    state["pending_alerts"][0]["escalated"] = True
    alert_id = tmp_db.insert_alert(
        "github:facebook/react", "version_upgrade", "warning", "d"
    )
    state["pending_alerts"][0]["alert_id"] = alert_id

    result = agent._node_explain(state)
    assert result["explanations"][alert_id]["inference"] == "常规修复版本"


def test_github_alert_generates_and_persists_explanation(tmp_db):
    payload = json.dumps({
        "facts": [{"text": "新版本修复了登录问题", "evidence_index": 0}],
        "inference": "该版本为常规修复",
        "search_query": "",
    })
    agent = _agent(explain_responses=[payload])
    state = _state_with_alert()
    alert_id = tmp_db.insert_alert(
        "github:facebook/react", "version_upgrade", "warning", "d"
    )
    state["pending_alerts"][0]["alert_id"] = alert_id

    result = agent._node_explain(state)
    explanation = result["explanations"][alert_id]
    assert explanation["facts"][0]["evidence_index"] == 0
    assert result["pending_alerts"][0]["explanation"]["inference"] == "该版本为常规修复"
    assert tmp_db.get_alert_explanation(alert_id)["inference"] == "该版本为常规修复"


def test_llm_failure_does_not_break_run(tmp_db, capsys):
    class _BoomClient:
        class _Completions:
            def create(self, **kwargs):
                raise RuntimeError("llm down")

        @property
        def chat(self):
            return types.SimpleNamespace(completions=self._Completions())

    agent = _agent()
    agent.client = _BoomClient()
    state = _state_with_alert()
    alert_id = tmp_db.insert_alert(
        "github:facebook/react", "version_upgrade", "warning", "d"
    )
    state["pending_alerts"][0]["alert_id"] = alert_id

    result = agent._node_explain(state)  # 不抛异常
    assert result["explanations"] == {}
    assert tmp_db.get_alert_explanation(alert_id) is None
    assert "llm down" in capsys.readouterr().err


def test_search_provider_failure_degrades_to_local_evidence(
    tmp_db, monkeypatch, capsys
):
    from explain import search

    def _boom():
        raise RuntimeError("provider down")

    monkeypatch.setattr(search, "get_search_provider", _boom)
    payload = json.dumps({
        "facts": [{"text": "新版本修复了登录问题", "evidence_index": 0}],
        "inference": "常规修复版本",
        "search_query": "react v19.2.0",
    })
    agent = _agent(explain_responses=[payload])
    result = agent._node_explain(_state_with_alert())
    assert result["explanations"][42]["inference"] == "常规修复版本"
    assert len(agent.client.calls) == 1
    assert "provider down" in capsys.readouterr().err


def test_explain_disabled_skips_everything(tmp_db, monkeypatch):
    import config

    monkeypatch.setattr(config, "EXPLAIN_ENABLED", False)
    agent = _agent(explain_responses=['{"facts": [], "inference": "x"}'])
    result = agent._node_explain(_state_with_alert())
    assert result == {}
    assert agent.client.calls == []


def _patch_webhook(monkeypatch, captured):
    from agent import core

    def fake_send(message, format="rich"):
        captured["message"] = message
        return {"results": [{"channel": "console", "sent": True}]}

    monkeypatch.setattr(core.notifier_tools, "send_webhook_alert", fake_send)


def test_notify_message_contains_explanation(tmp_db, monkeypatch):
    captured = {}
    _patch_webhook(monkeypatch, captured)

    agent = _agent()
    agent._notify({
        "product_id": "github:facebook/react",
        "severity": "warning",
        "detail": "新版本发布",
        "alert_id": 5,
        "explanation": {
            "facts": [{"text": "修复了登录问题", "evidence_index": 0}],
            "inference": "常规修复版本",
        },
    })
    assert "🔍 事实" in captured["message"]
    assert "- 修复了登录问题" in captured["message"]
    assert "💡 推断（未经证实）" in captured["message"]
    assert "常规修复版本" in captured["message"]


def test_notify_message_without_explanation_has_no_block(tmp_db, monkeypatch):
    captured = {}
    _patch_webhook(monkeypatch, captured)

    agent = _agent()
    agent._notify({
        "product_id": "ecommerce:H1", "severity": "warning",
        "detail": "价格小跌", "alert_id": 6,
    })
    assert "🔍 事实" not in captured["message"]
    assert "💡 推断" not in captured["message"]


def test_notification_log_keeps_long_message(tmp_db, monkeypatch):
    import config

    captured = {}
    _patch_webhook(monkeypatch, captured)

    agent = _agent()
    agent._notify({
        "product_id": "github:facebook/react", "severity": "warning",
        "detail": "新版本发布", "alert_id": 9,
        "explanation": {
            "facts": [],
            "inference": "长" * (config.NOTIFICATION_MESSAGE_MAX + 200),
        },
    })
    row = tmp_db.execute("SELECT message FROM notification_logs ORDER BY id DESC")[0]
    assert len(row["message"]) == config.NOTIFICATION_MESSAGE_MAX


def test_collection_outcome_all_success():
    from agent.core import _collection_outcome

    messages = [
        {"role": "assistant", "tool_calls": [{"id": "c1", "function": {
            "name": "collect_latest_release", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1",
         "content": json.dumps({"product_id": "github:a/b", "value": "v1"})},
    ]
    assert _collection_outcome(messages) == (True, None)


def test_collection_outcome_all_failed_keeps_error():
    from agent.core import _collection_outcome

    messages = [
        {"role": "assistant", "tool_calls": [{"id": "c1", "function": {
            "name": "collect_latest_release", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1",
         "content": json.dumps({"error": "SSLError: CERTIFICATE_VERIFY_FAILED"})},
    ]
    ok, summary = _collection_outcome(messages)
    assert ok is False
    assert "CERTIFICATE_VERIFY_FAILED" in summary


def test_collection_outcome_mixed_is_success():
    from agent.core import _collection_outcome

    messages = [
        {"role": "assistant", "tool_calls": [{"id": "c1", "function": {
            "name": "collect_latest_release", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1",
         "content": json.dumps({"error": "boom"})},
        {"role": "assistant", "tool_calls": [{"id": "c2", "function": {
            "name": "collect_appstore_rating", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c2",
         "content": json.dumps({"value": 4.2})},
    ]
    assert _collection_outcome(messages) == (True, None)


def test_collection_outcome_without_collect_calls_is_unknown():
    from agent.core import _collection_outcome

    assert _collection_outcome([]) == (None, None)
    messages = [
        {"role": "assistant", "tool_calls": [{"id": "c1", "function": {
            "name": "get_baseline", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1",
         "content": json.dumps({"baseline_value": 1})},
    ]
    assert _collection_outcome(messages) == (None, None)


def test_run_records_collection_outcome(tmp_db, monkeypatch):
    """采集失败必须落到 eval_runs，而不是记成一次干净的成功。"""
    from agent import core

    agent = core.Agent.__new__(core.Agent)
    agent.model = "fake"
    agent.approval_provider = None
    captured = {}
    monkeypatch.setattr(core, "_collection_outcome", lambda msgs: (False, "boom"))
    monkeypatch.setattr(
        core.eval_tools, "record_run",
        lambda **kw: captured.update(kw) or {"recorded": True},
    )
    agent._record_eval(
        task="t", success=True, latency_ms=1, messages=[],
        product_id="github:a/b",
    )
    assert captured["collection_ok"] is False
    assert captured["error_summary"] == "boom"
    assert captured["product_id"] == "github:a/b"
