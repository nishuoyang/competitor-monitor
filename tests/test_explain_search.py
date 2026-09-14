"""搜索 provider 扩展点测试（零网络）。"""

from __future__ import annotations

from explain import search


class _DummyProvider:
    name = "dummy"

    def search(self, query, max_results=5):
        return []


def test_disabled_by_default(monkeypatch):
    monkeypatch.setattr(search.config, "EXPLAIN_SEARCH_PROVIDER", "")
    assert search.get_search_provider() is None


def test_unknown_provider_returns_none(monkeypatch):
    monkeypatch.setattr(search.config, "EXPLAIN_SEARCH_PROVIDER", "nope")
    assert search.get_search_provider() is None


def test_registered_provider_is_returned(monkeypatch):
    monkeypatch.setitem(search.PROVIDERS, "dummy", _DummyProvider)
    monkeypatch.setattr(search.config, "EXPLAIN_SEARCH_PROVIDER", "dummy")
    provider = search.get_search_provider()
    assert provider is not None
    assert provider.name == "dummy"
