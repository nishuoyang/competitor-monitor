"""GitHub Release 采集器 —— 拉取仓库的最新 release。

数据源：GitHub REST API v3，端点 ``GET /repos/{owner}/{repo}/releases/latest``
https://docs.github.com/en/rest/releases/releases#get-the-latest-release

产出指标：
    - ``latest_version``: 最新 release 的 tag_name
    - ``release_time``:   最新 release 的 published_at
    - ``release_notes``:  最新 release 的 body
"""

from __future__ import annotations

from typing import Any

import requests
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

import config
from collectors.base import Collector, CollectorError

_API = "https://api.github.com/repos/{owner}/{repo}/releases/latest"
_TAGS_API = "https://api.github.com/repos/{owner}/{repo}/tags?per_page=1"


class GitHubReleaseCollector(Collector):
    """Collects the latest GitHub release for a repo via the REST API."""

    source = "github"

    def collect(self, owner: str, repo: str) -> dict[str, Any]:
        """Fetch the latest release of ``owner/repo``.

        Falls back gracefully when the repo has no GitHub Releases (common
        for large projects that only tag versions, e.g. django/django):
        1. GET /releases/latest        — the normal path
        2. GET /releases?per_page=1    — latest release if not marked latest
        3. GET /tags?per_page=1        — latest tag as the version

        Args:
            owner: GitHub user or organization name.
            repo: repository name.

        Returns:
            Canonical observation dict with metric ``latest_version``
            (other release fields are attached as extras for the Agent).
        """
        product_id = f"github:{owner}/{repo}"
        url = _API.format(owner=owner, repo=repo)
        try:
            data = self._get_json(url)
        except requests.HTTPError as e:
            if e.response.status_code != 404:
                raise CollectorError(f"GitHub API request failed for {product_id}: {e}") from e
            # No "latest" release — try the releases list, then tags.
            data = self._fallback(owner, repo, product_id)
        except requests.RequestException as e:
            raise CollectorError(f"GitHub API request failed for {product_id}: {e}") from e

        tag = data.get("tag_name")
        if not tag:
            raise CollectorError(f"GitHub response for {product_id} has no tag_name")

        published_at = data.get("published_at")
        body = (data.get("body") or "").strip() or "(no release notes)"

        obs = self._observation(product_id, "latest_version", tag)
        obs["extras"] = {
            "release_time": published_at,
            "release_notes": body,
            "html_url": data.get("html_url"),
        }
        return obs

    def _fallback(self, owner: str, repo: str, product_id: str) -> dict[str, Any]:
        """Latest release from the list endpoint, else the newest tag.

        A repo may publish releases without marking one "latest", or may
        have no releases at all (tags only). Both cases are covered here.
        """
        list_url = f"https://api.github.com/repos/{owner}/{repo}/releases?per_page=1"
        try:
            releases = self._get_json(list_url)
        except requests.RequestException as e:
            raise CollectorError(f"GitHub API request failed for {product_id}: {e}") from e
        if isinstance(releases, list) and releases:
            return releases[0]

        tags_url = _TAGS_API.format(owner=owner, repo=repo)
        try:
            tags = self._get_json(tags_url)
        except requests.RequestException as e:
            raise CollectorError(f"GitHub API request failed for {product_id}: {e}") from e
        if isinstance(tags, list) and tags:
            return {
                "tag_name": tags[0]["name"],
                "published_at": None,
                "body": None,
                "html_url": tags[0].get("zipball_url"),
            }
        raise CollectorError(
            f"GitHub repo {product_id} has no releases or tags"
        )

    @retry(
        reraise=True,
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        retry=retry_if_exception_type((requests.RequestException,)),
    )
    def _get_json(self, url: str) -> dict[str, Any]:
        """GET with tenacity exponential backoff (3 attempts max)."""
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "competitor-monitor",
        }
        if config.GITHUB_TOKEN:
            headers["Authorization"] = f"Bearer {config.GITHUB_TOKEN}"
        resp = requests.get(url, headers=headers, timeout=15)
        resp.raise_for_status()
        return resp.json()
