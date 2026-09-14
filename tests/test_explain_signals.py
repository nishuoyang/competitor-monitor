"""本地证据收集测试（零网络）。"""

from __future__ import annotations

import json

from explain import signals


def _assistant_call(call_id, name, args):
    return {
        "role": "assistant",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ],
    }


def _tool_result(call_id, payload):
    return {"role": "tool", "tool_call_id": call_id, "content": json.dumps(payload)}


def test_github_evidence_from_transcript():
    messages = [
        _assistant_call("c1", "collect_latest_release", {"owner": "facebook", "repo": "react"}),
        _tool_result(
            "c1",
            {
                "product_id": "github:facebook/react",
                "metric": "latest_version",
                "value": "v19.2.0",
                "extras": {
                    "release_notes": "修复登录问题",
                    "html_url": "https://github.com/facebook/react/releases/tag/v19.2.0",
                },
            },
        ),
    ]
    evidence = signals.collect_evidence("github:facebook/react", messages)
    assert len(evidence) == 1
    assert evidence[0]["kind"] == "release_notes"
    assert "修复登录问题" in evidence[0]["text"]
    assert "v19.2.0" in evidence[0]["text"]
    assert evidence[0]["url"].endswith("v19.2.0")


def test_github_evidence_includes_version_change():
    messages = [
        _assistant_call(
            "c2",
            "compare_version_change",
            {
                "product_id": "github:facebook/react",
                "metric": "latest_version",
                "days": 30,
                "current": "v19.2.0",
            },
        ),
        _tool_result(
            "c2",
            {
                "product_id": "github:facebook/react",
                "metric": "latest_version",
                "current": "v19.2.0",
                "previous": "v19.1.0",
                "change": "upgrade",
            },
        ),
    ]
    evidence = signals.collect_evidence("github:facebook/react", messages)
    assert "version_change" in {e["kind"] for e in evidence}


def test_github_evidence_ignores_other_products():
    messages = [
        _assistant_call("c3", "collect_latest_release", {"owner": "vercel", "repo": "next.js"}),
        _tool_result(
            "c3",
            {
                "product_id": "github:vercel/next.js",
                "value": "v1",
                "extras": {"release_notes": "别的仓库"},
            },
        ),
    ]
    assert signals.collect_evidence("github:facebook/react", messages) == []


def test_github_evidence_survives_malformed_payload():
    messages = [
        _assistant_call("c4", "collect_latest_release", {"owner": "a", "repo": "b"}),
        {"role": "tool", "tool_call_id": "c4", "content": "not json"},
    ]
    assert signals.collect_evidence("github:a/b", messages) == []


def test_unknown_source_returns_empty():
    assert signals.collect_evidence("ecommerce:P1001", []) == []


def _reviews_fixture() -> dict:
    import pathlib

    path = pathlib.Path(__file__).parent / "fixtures" / "appstore_reviews.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_parse_appstore_reviews_skips_metadata_entry():
    evidence = signals.parse_appstore_reviews(_reviews_fixture(), "appstore:284882215")
    assert len(evidence) == 2
    assert all(e["kind"] == "review" for e in evidence)
    assert evidence[0]["meta"]["rating"] == 1
    assert "登录一直失败" in evidence[0]["text"]


def test_parse_appstore_reviews_respects_limit():
    payload = _reviews_fixture()
    payload["feed"]["entry"] = payload["feed"]["entry"] * 30
    evidence = signals.parse_appstore_reviews(payload, "appstore:284882215")
    assert len(evidence) == signals.REVIEWS_MAX


def test_parse_appstore_reviews_handles_empty_payload():
    assert signals.parse_appstore_reviews({}, "appstore:1") == []
    assert signals.parse_appstore_reviews({"feed": {}}, "appstore:1") == []


def test_appstore_evidence_returns_empty_on_network_error(monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("network down")

    monkeypatch.setattr(signals.requests, "get", boom)
    assert signals._appstore_evidence("appstore:284882215", []) == []


def test_appstore_evidence_uses_country_from_transcript(monkeypatch):
    captured = {}

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return _reviews_fixture()

    def fake_get(url, **kwargs):
        captured["url"] = url
        return _Resp()

    monkeypatch.setattr(signals.requests, "get", fake_get)
    messages = [
        _assistant_call(
            "c9",
            "collect_appstore_rating",
            {"app_id": "284882215", "country": "us"},
        ),
        _tool_result(
            "c9",
            {
                "product_id": "appstore:284882215",
                "value": 4.2,
                "extras": {"country": "us"},
            },
        ),
    ]
    evidence = signals._appstore_evidence("appstore:284882215", messages)
    assert evidence
    assert "/us/rss/" in captured["url"]


def test_appstore_collector_includes_country_in_observation(monkeypatch):
    from collectors import appstore_collector

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "results": [
                    {
                        "averageUserRating": 4.2,
                        "userRatingCount": 100,
                        "trackName": "Facebook",
                        "artworkUrl100": "https://example.com/icon.jpg",
                    }
                ]
            }

    monkeypatch.setattr(appstore_collector.requests, "get", lambda *args, **kwargs: _Resp())
    observation = appstore_collector.AppStoreCollector().collect(
        "284882215", country="us"
    )
    assert observation["extras"]["country"] == "us"
