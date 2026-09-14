"""外部搜索扩展点 —— 默认关闭。

新增一家 provider：实现一个带 ``name`` 属性与 ``search()`` 方法的类，
然后加进下面的 PROVIDERS 注册表。图、explain 节点、存储都不需要改动。
"""

from __future__ import annotations

from typing import Callable, Protocol, TypedDict

import config


class SearchResult(TypedDict):
    title: str
    url: str
    snippet: str


class SearchProvider(Protocol):
    """Minimal interface every search backend must satisfy."""

    name: str

    def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        """Run one query. Implementations may raise; callers degrade."""
        ...


# name -> zero-argument factory
PROVIDERS: dict[str, Callable[[], SearchProvider]] = {}


def get_search_provider() -> SearchProvider | None:
    """Return the configured provider, or None when search is disabled."""
    name = (config.EXPLAIN_SEARCH_PROVIDER or "").strip()
    if not name:
        return None
    factory = PROVIDERS.get(name)
    if factory is None:
        return None
    return factory()
