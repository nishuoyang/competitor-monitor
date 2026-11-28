"""告警与通知审计的查询用例。

只做读：告警的产生仍然在 ``tools/alert.py``（确定性去重/升级），发送在
``tools/notifier.py``。这里给页面与 ``/v1/alerts`` 提供同一份检索语义。
"""

from __future__ import annotations

from typing import Any

from tools.helpers import get_db


class AlertService:
    def list(
        self,
        *,
        days: int = 7,
        severity: str | None = None,
        product_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return get_db().query_alerts(days, severity, product_id)

    def recent(self, *, days: int = 7, limit: int = 10) -> list[dict[str, Any]]:
        return get_db().query_alerts(days=days, limit=limit)

    def count_since(self, iso_timestamp: str) -> int:
        """某时刻之后的告警数（概览页「今日告警」用）。"""
        rows = get_db().execute(
            "SELECT COUNT(*) AS n FROM alerts WHERE created_at >= ?",
            (iso_timestamp,),
        )
        return int(rows[0]["n"])

    def notification_summary(self, days: int = 7) -> dict[str, Any]:
        return get_db().notification_summary(days)

    def notification_logs(self, days: int = 7) -> list[dict[str, Any]]:
        return get_db().query_notifications(days)
