"""告警创建与去重工具。"""

from __future__ import annotations

from typing import Any

import config
from storage.database import Database
from tools import helpers


def create_alert(
    product_id: str, severity: str, detail: str, alert_type: str = "anomaly"
) -> dict[str, Any]:
    """Create an alert record for a product.

    Deduplicates automatically: if an alert of the same product+type exists
    within DEDUP_WINDOW_HOURS, the new alert is suppressed AND the existing
    one escalates — a repeated anomaly (warning → critical) gets noticed.

    Args:
        product_id: product identifier, e.g. "github:facebook/react".
        severity: "info" | "warning" | "critical".
        detail: human-readable description of the alert, composed by the Agent.
        alert_type: category used for deduplication, e.g. "version_drop".
            Defaults to "anomaly".

    Returns:
        {"alert_id": int, "created": bool, "escalated": bool, "reason": str}
        created is False when a duplicate (same product + type within
        DEDUP_WINDOW_HOURS) was found and the alert was suppressed.
    """
    db: Database = helpers.get_db()
    # P1-5: dedup + escalation in ONE DB transaction. The old SELECT-then-
    # INSERT used two separate lock acquisitions, so concurrent checks could
    # both see "no duplicate" and write two rows. ``should_notify`` also
    # makes an escalation fire once instead of on every repeat.
    return db.create_alert_atomic(
        product_id, alert_type, severity, detail, config.DEDUP_WINDOW_HOURS
    )


# Escalation policy now lives in Database.create_alert_atomic() so that the
# read-modify-write is atomic. Kept here as a note: warning -> critical fires
# should_notify=True exactly once; repeated criticals are re-confirmations
# with should_notify=False; info never escalates.


def check_duplicate_alert(
    product_id: str, alert_type: str, hours: int | None = None
) -> dict[str, Any]:
    """Check whether an alert already exists for product+type within a window.

    Args:
        product_id: product identifier.
        alert_type: alert category, e.g. "version_drop".
        hours: dedup window in hours. Defaults to config.DEDUP_WINDOW_HOURS.

    Returns:
        {"is_duplicate": bool, "existing_alert_id": int | None,
         "existing_created_at": str | None}
    """
    db = helpers.get_db()
    if hours is None:
        hours = config.DEDUP_WINDOW_HOURS
    existing = db.find_recent_alert(product_id, alert_type, hours)
    return {
        "is_duplicate": existing is not None,
        "existing_alert_id": existing["id"] if existing else None,
        "existing_created_at": existing["created_at"] if existing else None,
    }


# --- registrations -------------------------------------------------------

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "create_alert",
            "description": (
                "Create an alert for a product. Deduplicates automatically: "
                "if an alert of the same product+type exists within the "
                "dedup window (default 24h), it is suppressed and no new "
                "row is written. Call only after confirming an anomaly."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {
                        "type": "string",
                        "description": "Product identifier, e.g. github:facebook/react",
                    },
                    "severity": {
                        "type": "string",
                        "enum": ["info", "warning", "critical"],
                        "description": "Severity level of the alert",
                    },
                    "detail": {
                        "type": "string",
                        "description": "Human-readable alert description",
                    },
                    "alert_type": {
                        "type": "string",
                        "description": (
                            "Category used for dedup, e.g. version_drop, "
                            "price_spike. Default 'anomaly'"
                        ),
                    },
                },
                "required": ["product_id", "severity", "detail"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_duplicate_alert",
            "description": (
                "Check whether an alert of the same product+type already "
                "exists within the given window (default 24h). Use before "
                "creating an alert to avoid spamming."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {
                        "type": "string",
                        "description": "Product identifier",
                    },
                    "alert_type": {
                        "type": "string",
                        "description": "Alert category",
                    },
                    "hours": {
                        "type": "integer",
                        "description": "Optional dedup window in hours",
                    },
                },
                "required": ["product_id", "alert_type"],
            },
        },
    },
]
