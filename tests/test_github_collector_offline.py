"""GitHub Release 采集器的离线回归（零网络、零 API key）。

P2-5：此前 GitHub 采集器只有真实 API 的网络测试覆盖，离线套件完全空白。
这里用 monkeypatch 替换 _get_json / requests.get，覆盖正常路径、404 两级
回退、无 tag、异常与 token header。
"""

from __future__ import annotations

import types

import pytest
import requests

from collectors.base import CollectorError
from collectors.github_collector import GitHubReleaseCollector


def _http_error(status: int) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f"HTTP {status}", response=response)


def _release(tag="v19.2.8", notes="fixed a bug"):
    return {
        "tag_name": tag,
        "published_at": "2026-11-01T10:00:00Z",
        "body": notes,
        "html_url": "https://github.com/facebook/react/releases/tag/" + tag,
    }


def test_latest_release_happy_path(monkeypatch):
    collector = GitHubReleaseCollector()
    urls = []

    def fake_get(url):
        urls.append(url)
        return _release()

    monkeypatch.setattr(collector, "_get_json", fake_get)
    obs = collector.collect("facebook", "react")
    assert urls and urls[0].endswith("/releases/latest")
    assert obs["product_id"] == "github:facebook/react"
    assert obs["metric"] == "latest_version"
    assert obs["value"] == "v19.2.8"
    assert obs["extras"]["release_notes"] == "fixed a bug"
    assert obs["extras"]["release_time"] == "2026-11-01T10:00:00Z"
    assert "collected_at" in obs


def test_404_falls_back_to_releases_list(monkeypatch):
    collector = GitHubReleaseCollector()
    urls = []

    def fake_get(url):
        urls.append(url)
        if url.endswith("/releases/latest"):
            raise _http_error(404)
        return [_release(tag="v1.2.3")]

    monkeypatch.setattr(collector, "_get_json", fake_get)
    obs = collector.collect("django", "django")
    assert any("releases?per_page=1" in u for u in urls)
    assert obs["value"] == "v1.2.3"


def test_no_releases_falls_back_to_tags(monkeypatch):
    collector = GitHubReleaseCollector()
    urls = []

    def fake_get(url):
        urls.append(url)
        if url.endswith("/releases/latest"):
            raise _http_error(404)
        if "releases?per_page=1" in url:
            return []
        return [{"name": "5.2.1", "zipball_url": "https://api.github.com/x.zip"}]

    monkeypatch.setattr(collector, "_get_json", fake_get)
    obs = collector.collect("django", "django")
    assert any("tags?per_page=1" in u for u in urls)
    assert obs["value"] == "5.2.1"
    assert obs["extras"]["release_notes"] == "(no release notes)"


def test_no_releases_and_no_tags_raises(monkeypatch):
    collector = GitHubReleaseCollector()

    def fake_get(url):
        if url.endswith("/releases/latest"):
            raise _http_error(404)
        return []

    monkeypatch.setattr(collector, "_get_json", fake_get)
    with pytest.raises(CollectorError, match="no releases or tags"):
        collector.collect("empty", "repo")


def test_non_404_http_error_is_reported(monkeypatch):
    collector = GitHubReleaseCollector()

    def fake_get(url):
        raise _http_error(403)

    monkeypatch.setattr(collector, "_get_json", fake_get)
    with pytest.raises(CollectorError, match="GitHub API request failed"):
        collector.collect("private", "repo")


def test_missing_tag_name_raises(monkeypatch):
    collector = GitHubReleaseCollector()
    monkeypatch.setattr(collector, "_get_json", lambda url: {"body": "no tag"})
    with pytest.raises(CollectorError, match="no tag_name"):
        collector.collect("weird", "repo")


def test_github_token_is_sent_as_bearer(monkeypatch):
    import config

    monkeypatch.setattr(config, "GITHUB_TOKEN", "ghp-test-token")
    captured = {}

    def fake_requests_get(url, headers=None, timeout=None):
        captured["headers"] = headers
        return types.SimpleNamespace(
            raise_for_status=lambda: None, json=lambda: _release()
        )

    monkeypatch.setattr(
        "collectors.github_collector.requests.get", fake_requests_get
    )
    GitHubReleaseCollector().collect("facebook", "react")
    assert captured["headers"]["Authorization"] == "Bearer ghp-test-token"
