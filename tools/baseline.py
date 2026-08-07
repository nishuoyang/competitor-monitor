"""Baseline query and numeric comparison tools.

The Agent may NOT do arithmetic: all comparisons are delegated to
:func:`compare_metrics`, which implements exact, deterministic logic.
"""

from __future__ import annotations

import statistics
from typing import Any

import config
from storage.database import Database
from tools import helpers


def get_baseline(
    product_id: str, metric: str, days: int
) -> dict[str, Any]:
    """Get the historical baseline of a product metric.

    Computes the baseline as the mean of all raw_data values collected for
    (product_id, metric) within the last `days` days. The result is cached
    in the baselines table.

    Args:
        product_id: product identifier, e.g. "github:facebook/react".
        metric: metric name, e.g. "latest_version".
        days: lookback window in days (>= 1).

    Returns:
        {
            "product_id", "metric", "window_days",
            "baseline_value": mean or null if no data,
            "data_points": sample count,
            "values": raw values used (for the Agent's context),
            "baseline_updated_at"
        }
    """
    db: Database = helpers.get_db()
    days = max(1, int(days))

    cached = db.get_baseline(product_id, metric, days)
    rows = db.query_raw(product_id, metric, days)
    values = [r["value"] for r in rows]
    numeric = [v for v in values if isinstance(v, (int, float))]

    baseline = sum(numeric) / len(numeric) if numeric else None
    if baseline is not None:
        db.update_baseline(product_id, metric, baseline, days)

    return {
        "product_id": product_id,
        "metric": metric,
        "window_days": days,
        "baseline_value": baseline,
        "data_points": len(rows),
        "values": values,
        "cached_value": (cached or {}).get("value"),
        "baseline_updated_at": (
            (cached or {}).get("updated_at") if not rows else None
        ),
    }


def compare_metrics(
    current: float,
    baseline: float,
    threshold: float | None = None,
    allow_upward: bool = False,
) -> dict[str, Any]:
    """Compare a current value against its baseline, exactly.

    Deterministic numeric comparison only — no LLM judgement involved.

    Args:
        current: observed value.
        baseline: historical baseline value.
        threshold: relative deviation ratio that counts as an anomaly,
            e.g. 0.1 means +/-10%. Defaults to config.THRESHOLD_RATIO.
        allow_upward: if True, upward deviations (improvements) are not
            anomalies. Default False — both directions are flagged.

    Returns:
        {
            "is_anomaly": bool,
            "direction": "up" | "down" | "none",
            "current", "baseline",
            "deviation_ratio": |current - baseline| / baseline (0 if baseline == 0),
            "threshold_used": float,
            "reason": human-readable explanation
        }
    """
    if threshold is None:
        threshold = config.THRESHOLD_RATIO

    current = float(current)
    baseline = float(baseline)
    if baseline == 0:
        # Division by zero: any nonzero current value counts as a deviation.
        deviation = float("inf") if current != 0 else 0.0
        direction = "up" if current > 0 else ("down" if current < 0 else "none")
    else:
        deviation = abs(current - baseline) / abs(baseline)
        direction = "up" if current > baseline else ("down" if current < baseline else "none")

    is_anomaly = deviation > threshold
    if is_anomaly and allow_upward and direction == "up":
        is_anomaly = False

    reason = (
        f"current={current} baseline={baseline} deviation={deviation:.2%} "
        f"threshold={threshold:.0%} -> {'ANOMALY' if is_anomaly else 'OK'}"
    )
    return {
        "is_anomaly": is_anomaly,
        "direction": direction,
        "current": current,
        "baseline": baseline,
        "deviation_ratio": deviation,
        "threshold_used": threshold,
        "reason": reason,
    }


def _baseline_mean(values: list[Any]) -> float | None:
    """Mean of numeric values; None if none are numeric."""
    numeric = [v for v in values if isinstance(v, (int, float))]
    return sum(numeric) / len(numeric) if numeric else None


def get_statistics(
    product_id: str, metric: str, days: int
) -> dict[str, Any]:
    """Descriptive statistics (mean/median/stddev) of a metric's history.

    Helpful context for the Agent when judging releases or trends.

    Args:
        product_id: product identifier.
        metric: metric name.
        days: lookback window in days.

    Returns:
        {"data_points", "mean", "median", "stddev", "min", "max"} — null
        fields when fewer than 2 numeric data points are available.
    """
    db = helpers.get_db()
    rows = db.query_raw(product_id, metric, days)
    numeric = [r["value"] for r in rows if isinstance(r["value"], (int, float))]
    if not numeric:
        return {"data_points": 0, "mean": None, "median": None, "stddev": None, "min": None, "max": None}
    if len(numeric) == 1:
        v = numeric[0]
        return {"data_points": 1, "mean": v, "median": v, "stddev": None, "min": v, "max": v}
    return {
        "data_points": len(numeric),
        "mean": sum(numeric) / len(numeric),
        "median": statistics.median(numeric),
        "stddev": statistics.pstdev(numeric),
        "min": min(numeric),
        "max": max(numeric),
    }


def _numeric_values(db: Database, product_id: str, metric: str, days: int) -> list[float]:
    return [
        r["value"]
        for r in db.query_raw(product_id, metric, days)
        if isinstance(r["value"], (int, float))
    ]


# --- registrations -------------------------------------------------------

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_baseline",
            "description": (
                "Query the historical baseline of a product metric: the mean "
                "of values collected over the last `days` days. Use before "
                "comparing a current value."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {
                        "type": "string",
                        "description": "Product identifier, e.g. github:facebook/react",
                    },
                    "metric": {
                        "type": "string",
                        "description": "Metric name, e.g. latest_version",
                    },
                    "days": {
                        "type": "integer",
                        "description": "Lookback window in days",
                    },
                },
                "required": ["product_id", "metric", "days"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compare_metrics",
            "description": (
                "Exact numeric comparison of a current value against a "
                "baseline. Returns whether the deviation exceeds the "
                "threshold (default 10%). Use this for ALL numerical "
                "comparisons — do not do arithmetic yourself."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "current": {
                        "type": "number",
                        "description": "Currently observed value",
                    },
                    "baseline": {
                        "type": "number",
                        "description": "Baseline value to compare against",
                    },
                    "threshold": {
                        "type": "number",
                        "description": (
                            "Optional relative deviation threshold, "
                            "e.g. 0.2 = 20%. Defaults to 0.1"
                        ),
                    },
                    "allow_upward": {
                        "type": "boolean",
                        "description": (
                            "If true, upward deviations are not anomalies. "
                            "Default false"
                        ),
                    },
                },
                "required": ["current", "baseline"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_statistics",
            "description": (
                "Descriptive statistics (mean, median, stddev, min, max) of "
                "a metric's history. Optional context for trend analysis."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {
                        "type": "string",
                        "description": "Product identifier",
                    },
                    "metric": {
                        "type": "string",
                        "description": "Metric name",
                    },
                    "days": {
                        "type": "integer",
                        "description": "Lookback window in days",
                    },
                },
                "required": ["product_id", "metric", "days"],
            },
        },
    },
]
