"""采集器基类 —— 所有数据源的统一接口。

每个采集器实现 :meth:`collect`，返回单条规范格式的观测数据 dict：

    {
        "product_id": str,      # 稳定标识符，如 "github:facebook/react"
        "metric": str,          # 指标名，如 "latest_version"、"rating"
        "value": Any,           # 可 JSON 序列化的值
        "collected_at": str,    # 采集时刻的 ISO-8601 时间戳
    }

新增数据源（电商、App Store 等）只需继承 :class:`Collector` 并在工厂中注册，
Agent 即可按名称寻址调用。
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any


class CollectorError(Exception):
    """Raised when a collector cannot produce a valid observation."""


class Collector(ABC):
    """Base class for all data-source collectors.

    Attributes:
        source: short data-source name used in product_id, e.g. "github".
    """

    source: str = "unknown"

    def __init__(self) -> None:
        # (product_id, metric) -> latest collected value; lets collectors
        # emit a diff against the previous run.
        self._last: dict[tuple[str, str], Any] = {}

    @abstractmethod
    def collect(self, **kwargs: Any) -> dict[str, Any]:
        """Fetch one observation from the external data source.

        Keyword arguments are source-specific (e.g. ``owner``/``repo``).

        Returns:
            A single observation dict (see module docstring).
        Raises:
            CollectorError: if the data source is unreachable or the
                response cannot be parsed.
        """

    def _observation(
        self, product_id: str, metric: str, value: Any
    ) -> dict[str, Any]:
        """Build a canonical observation dict (shared by all collectors)."""
        return {
            "product_id": product_id,
            "metric": metric,
            "value": value,
            "collected_at": datetime.now().isoformat(timespec="seconds"),
        }

    def _previous(self, product_id: str, metric: str) -> Any:
        """Value collected in the previous run, or None."""
        return self._last.get((product_id, metric))

    def _remember(self, product_id: str, metric: str, value: Any) -> None:
        self._last[(product_id, metric)] = value

    def __repr__(self) -> str:
        return f"<{type(self).__name__} source={self.source}>"


# ---------------------------------------------------------------------------
# Factory (strategy pattern)
# ---------------------------------------------------------------------------

def _collector_classes() -> list[type[Collector]]:
    """All registered collector classes, by source name."""
    from collectors.appstore_collector import AppStoreCollector
    from collectors.ecommerce_collector import (
        ECommerceDemoCollector,
        ECommerceHttpCollector,
    )
    from collectors.github_collector import GitHubReleaseCollector
    from collectors.jsonld_collector import JsonLdProductCollector
    from collectors.product_feed_collector import ProductFeedCollector

    return [
        GitHubReleaseCollector,
        ECommerceHttpCollector,
        ECommerceDemoCollector,
        ProductFeedCollector,
        JsonLdProductCollector,
        AppStoreCollector,
    ]


def create_collector(source: str) -> Collector:
    """Instantiate a collector by source name.

    Raises:
        ValueError: if no collector is registered for `source`.
    """
    for cls in _collector_classes():
        if cls.source == source:
            return cls()
    raise ValueError(f"Unknown collector source: {source!r}")


def get_observation_json(obs: dict[str, Any]) -> str:
    """Serialize an observation for tool-result display / storage."""
    return json.dumps(obs, ensure_ascii=False)
