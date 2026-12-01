"""解释生成测试（零网络，假 client）。"""

from __future__ import annotations

import json
import types

from explain import generator


class _FakeClient:
    """Returns queued contents; records the kwargs of every call."""

    def __init__(self, contents):
        self.contents = list(contents)
        self.calls = []

    class _Completions:
        def __init__(self, owner):
            self.owner = owner

        def create(self, **kwargs):
            self.owner.calls.append(kwargs)
            content = self.owner.contents.pop(0)
            msg = types.SimpleNamespace(content=content, tool_calls=None)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])

    @property
    def chat(self):
        return types.SimpleNamespace(completions=self._Completions(self))


def _evidence():
    return [
        {
            "kind": "review",
            "product_id": "appstore:1",
            "text": "[1 星] 登录失败\n更新后登录不上",
            "url": None,
            "meta": {"rating": 1},
        },
        {
            "kind": "review",
            "product_id": "appstore:1",
            "text": "[5 星] 还行",
            "url": None,
            "meta": {"rating": 5},
        },
    ]


def _alert():
    return {
        "product_id": "appstore:1",
        "severity": "warning",
        "detail": "评分从 4.5 降至 4.1",
        "alert_type": "rating_drop",
        "alert_id": 7,
    }


def test_generates_facts_and_inference():
    payload = json.dumps(
        {
            "facts": [{"text": "有用户反馈登录失败", "evidence_index": 0}],
            "inference": "可能与新版登录改动有关",
            "search_query": "",
        }
    )
    client = _FakeClient([payload])
    result = generator.generate_explanation(
        alert=_alert(),
        evidence=_evidence(),
        client=client,
        model="fake",
    )
    assert result["facts"][0]["text"] == "有用户反馈登录失败"
    assert result["inference"] == "可能与新版登录改动有关"
    assert result["search_used"] is False
    # 关键：解释调用绝不携带 tools
    assert all("tools" not in call for call in client.calls)


def test_invalid_json_falls_back_to_raw_text():
    client = _FakeClient(["这不是 JSON，只是一段解释文字"])
    result = generator.generate_explanation(
        alert=_alert(),
        evidence=_evidence(),
        client=client,
        model="fake",
    )
    assert result["facts"] == []
    assert "不是 JSON" in result["inference"]


def test_fact_with_out_of_range_evidence_index_is_dropped():
    payload = json.dumps(
        {
            "facts": [
                {"text": "合法", "evidence_index": 0},
                {"text": "越界", "evidence_index": 99},
            ],
            "inference": "x",
        }
    )
    client = _FakeClient([payload])
    result = generator.generate_explanation(
        alert=_alert(),
        evidence=_evidence(),
        client=client,
        model="fake",
    )
    assert [f["text"] for f in result["facts"]] == ["合法"]


def test_facts_are_capped_at_five():
    facts = [{"text": f"f{i}", "evidence_index": 0} for i in range(9)]
    client = _FakeClient([json.dumps({"facts": facts, "inference": "x"})])
    result = generator.generate_explanation(
        alert=_alert(),
        evidence=_evidence(),
        client=client,
        model="fake",
    )
    assert len(result["facts"]) == generator.FACTS_MAX


def test_long_text_is_truncated():
    client = _FakeClient(
        [
            json.dumps(
                {
                    "facts": [{"text": "长" * 500, "evidence_index": 0}],
                    "inference": "长" * 500,
                }
            )
        ]
    )
    result = generator.generate_explanation(
        alert=_alert(),
        evidence=_evidence(),
        client=client,
        model="fake",
    )
    assert len(result["facts"][0]["text"]) == generator.FACT_MAX_CHARS
    assert len(result["inference"]) == generator.INFERENCE_MAX_CHARS


def test_sources_are_built_from_evidence_not_from_llm():
    """LLM 返回的 URL 一律不采用，避免编造链接。"""
    client = _FakeClient(
        [
            json.dumps(
                {
                    "facts": [],
                    "inference": "x",
                    "sources": [
                        {"title": "编造的", "url": "https://evil.example"}
                    ],
                }
            )
        ]
    )
    result = generator.generate_explanation(
        alert=_alert(),
        evidence=_evidence(),
        client=client,
        model="fake",
    )
    assert all(s.get("url") != "https://evil.example" for s in result["sources"])


class _SearchProvider:
    name = "fake"

    def __init__(self, results=None, error=None):
        self.results = results or []
        self.error = error
        self.queries = []

    def search(self, query, max_results=5):
        self.queries.append(query)
        if self.error:
            raise self.error
        return self.results


def _evidence_client():
    """First call asks for a search; second call returns the final answer."""
    return _FakeClient([
        json.dumps({"facts": [], "inference": "本地信号不足",
                    "search_query": "react 登录 bug"}),
        json.dumps({"facts": [{"text": "有公开报道", "evidence_index": 0}],
                    "inference": "外部事件导致", "search_query": ""}),
    ])


def test_search_skipped_when_no_provider():
    client = _evidence_client()
    result = generator.generate_explanation(
        alert=_alert(), evidence=_evidence(), client=client, model="fake",
        search_provider=None,
    )
    assert len(client.calls) == 1
    assert result["search_used"] is False
    assert result["inference"] == "本地信号不足"


def test_search_runs_when_provider_present():
    provider = _SearchProvider(results=[
        {"title": "新闻", "url": "https://news.example/a", "snippet": "报道内容"},
    ])
    client = _evidence_client()
    result = generator.generate_explanation(
        alert=_alert(), evidence=_evidence(), client=client, model="fake",
        search_provider=provider,
    )
    assert len(client.calls) == 2
    assert result["search_used"] is True
    assert result["inference"] == "外部事件导致"
    assert provider.queries == ["react 登录 bug"]
    assert any(
        "报道内容" in str(m.get("content")) for m in client.calls[1]["messages"]
    )
    assert result["sources"] == [
        {"title": "新闻", "url": "https://news.example/a"}
    ]


def test_search_failure_falls_back_to_first_result():
    provider = _SearchProvider(error=RuntimeError("boom"))
    client = _evidence_client()
    result = generator.generate_explanation(
        alert=_alert(), evidence=_evidence(), client=client, model="fake",
        search_provider=provider,
    )
    assert len(client.calls) == 1
    assert result["search_used"] is False
    assert result["inference"] == "本地信号不足"


def test_empty_search_query_does_not_search():
    provider = _SearchProvider(results=[
        {"title": "x", "url": "https://x", "snippet": "y"},
    ])
    client = _FakeClient([
        json.dumps({"facts": [], "inference": "够了", "search_query": ""}),
    ])
    result = generator.generate_explanation(
        alert=_alert(), evidence=_evidence(), client=client, model="fake",
        search_provider=provider,
    )
    assert provider.queries == []
    assert len(client.calls) == 1
    assert result["search_used"] is False


def test_reasoning_effort_forwarded_when_configured(monkeypatch):
    """P1 回归：本地 thinking 模型必须能关闭思考，否则 content 为空。

    qwen3.5:4b-32k 的 1024 token 全耗在 reasoning 上，解释静默丢失。
    配置 EXPLAIN_REASONING_EFFORT=none 后经 extra_body 传给 provider。
    """
    from explain import generator as g

    monkeypatch.setattr(g.config, "EXPLAIN_REASONING_EFFORT", "none")
    client = _FakeClient([
        json.dumps({"facts": [], "inference": "ok", "search_query": ""})
    ])
    g._call(client, "qwen3.5:4b-32k", [{"role": "user", "content": "hi"}])
    assert client.calls[0]["extra_body"] == {"reasoning_effort": "none"}


def test_empty_content_degrades_to_inference_not_crash():
    """thinking 模型 content 为空时不得抛异常，降级为可展示文本。"""
    result = generator._parse("", _evidence())
    assert result["facts"] == []
    assert result["inference"] == ""
    assert result["search_query"] == ""
