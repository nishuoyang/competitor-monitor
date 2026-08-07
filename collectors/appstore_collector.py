"""App Store collector — reserved for phase 2 (not yet implemented).

Planned metric: ``rating`` (average user rating) of an iOS app, fetched
from the iTunes Search API.

To activate, implement :meth:`AppStoreCollector.collect` and register the
class in ``collectors.base._collector_classes``.
"""

from __future__ import annotations

from typing import Any

from collectors.base import Collector, CollectorError


class AppStoreCollector(Collector):
    """Placeholder collector for App Store ratings."""

    source = "appstore"

    def collect(self, **kwargs: Any) -> dict[str, Any]:
        raise CollectorError(
            "AppStoreCollector is not implemented yet (planned for phase 2)"
        )
