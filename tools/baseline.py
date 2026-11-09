"""基线查询与数值比较工具。

Agent 不允许做算术运算：所有比较都委托给 :func:`compare_metrics`，
它实现了精确、确定性的比较逻辑。

统计异常检测（:func:`detect_outliers`）是阈值规则的可选增强——
它标记偏离历史分布形状的点，而不仅是偏离均值的点。
"""

from __future__ import annotations

import re
import statistics
from typing import Any

import config
from storage.database import Database
from tools import helpers


def _ewma(values: list[float], alpha: float = 0.4) -> float:
    """Exponentially weighted mean — recent observations dominate.

    Opt-in only (P1-5). The arithmetic mean remains the default because it
    is an explicitly documented, tested behaviour of get_baseline.
    """
    result = float(values[0])
    for value in values[1:]:
        result = alpha * float(value) + (1 - alpha) * result
    return result


def get_baseline(
    product_id: str, metric: str, days: int, mode: str = "mean"
) -> dict[str, Any]:
    """Get the historical baseline of a product metric.

    Computes the baseline as the mean of all raw_data values collected for
    (product_id, metric) within the last `days` days. The result is cached
    in the baselines table.

    Args:
        product_id: product identifier, e.g. "github:facebook/react".
        metric: metric name, e.g. "latest_version".
        days: lookback window in days (>= 1).
        mode: "mean" (default, preserved behaviour) or "ewma" (opt-in
            promo-aware strategy, P1-5).

    Returns:
        {
            "product_id", "metric", "window_days", "mode",
            "baseline_value": mean/ewma or null if no data,
            "data_points": sample count,
            "values": raw values used (capped for the LLM context),
            "values_truncated", "baseline_updated_at"
        }
    """
    if mode not in ("mean", "ewma"):
        raise ValueError(f"Unknown baseline mode: {mode!r} (use 'mean' or 'ewma')")
    db: Database = helpers.get_db()
    days = max(1, int(days))

    cached = db.get_baseline(product_id, metric, days)
    rows = db.query_raw(product_id, metric, days)
    values = [r["value"] for r in rows]
    numeric = [v for v in values if isinstance(v, (int, float))]

    baseline = (
        _ewma(numeric) if (mode == "ewma" and numeric)
        else (sum(numeric) / len(numeric) if numeric else None)
    )
    # Only the default strategy owns the baselines cache; an opt-in mode
    # must not silently overwrite the cached mean.
    if baseline is not None and mode == "mean":
        db.update_baseline(product_id, metric, baseline, days)

    # P2-2: never echo a multi-thousand-point series back into the LLM.
    cap = config.BASELINE_CONTEXT_MAX_VALUES
    truncated = len(values) > cap
    return {
        "product_id": product_id,
        "metric": metric,
        "window_days": days,
        "mode": mode,
        "baseline_value": baseline,
        "data_points": len(rows),
        "values": values[-cap:] if truncated else values,
        "values_truncated": truncated,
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
    zero_baseline = baseline == 0
    if zero_baseline:
        # P1-5: Infinity used to leak into the LLM context and reports.
        # With no history, any nonzero observation is a 100% deviation —
        # a finite, explainable number that still trips the threshold.
        deviation = 1.0 if current != 0 else 0.0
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
    if zero_baseline:
        reason += " (baseline=0: absolute judgement, no Infinity)"
    return {
        "is_anomaly": is_anomaly,
        "direction": direction,
        "current": current,
        "baseline": baseline,
        "deviation_ratio": deviation,
        "threshold_used": threshold,
        "reason": reason,
    }


_PRERELEASE_RANK = {"a": 1, "alpha": 1, "b": 2, "beta": 2, "pre": 3, "preview": 3, "rc": 4}


def _parse_version(value: Any) -> tuple[tuple[int, int, int], int, int] | None:
    """Leniently parse a version string into a comparable tuple.

    Returns ``(numeric_parts, prerelease_rank, prerelease_num)`` where
    prerelease_rank=99 means a stable release (ranks above any prerelease).
    Handles "v16.3.2", "1.6.0", "langchain-core==1.6.0", "stable/5.1.x",
    "dsh-v0.1.1-rc.2", "2026.08.21". Returns None when no numeric version
    can be extracted.
    """
    s = str(value).strip()
    m = re.search(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", s)
    if not m:
        return None
    nums = tuple(int(g) for g in m.groups() if g is not None)
    nums = nums + (0,) * (3 - len(nums))  # pad: 1.0 == 1.0.0
    rest = s[m.end():]
    pm = re.search(r"[-_.]?(alpha|beta|pre|preview|rc|a|b)[-_.]?(\d+)?", rest)
    if pm:
        rank = _PRERELEASE_RANK.get(pm.group(1).lower(), 0)
        num = int(pm.group(2)) if pm.group(2) else 0
        return nums, rank, num
    return nums, 99, 0  # stable release


def compare_versions(current: str, previous: str) -> dict[str, Any]:
    """Deterministically classify a version change (no LLM judgement).

    Args:
        current: the just-collected version string, e.g. "v16.3.2".
        previous: the previously observed version string.

    Returns:
        {"change": "upgrade"|"downgrade"|"same"|"unknown",
         "current", "previous", "reason"}. "unknown" when neither string
         contains a parseable version and they differ (e.g. "nightly" vs
         "stable") — the caller should then judge by inspection.
    """
    a = _parse_version(current)
    b = _parse_version(previous)
    if a is None or b is None:
        change = "same" if str(current) == str(previous) else "unknown"
    else:
        change = "upgrade" if a > b else ("downgrade" if a < b else "same")
    return {
        "change": change,
        "current": str(current),
        "previous": str(previous),
        "reason": (
            f"current={current} previous={previous} -> {change.upper()}"
            if change != "unknown"
            else f"current={current} previous={previous} -> 无法解析版本号，需人工比对"
        ),
    }


def compare_version_change(
    product_id: str, metric: str, days: int, current: str
) -> dict[str, Any]:
    """Detect the GitHub release version change vs the PREVIOUS observation.

    get_baseline includes the current value (it is stored on collect), so
    comparing current against it always looks "unchanged". This tool instead
    compares against the last historical observation whose value differs
    from `current` — the true "previous version".

    Args:
        product_id: product identifier, e.g. "github:vercel/next.js".
        metric: metric name, e.g. "latest_version".
        days: lookback window in days.
        current: the just-collected version string, e.g. "v16.3.2".

    Returns:
        {"product_id", "metric", "window_days", "current", "previous",
         "change", "data_points", "reason"} where change is
         "upgrade" | "downgrade" | "same" | "first" | "unknown".
         "first" = no previous observation (first check or version unchanged
         since the first check) — not an alert case.
    """
    db = helpers.get_db()
    rows = db.query_raw(product_id, metric, days)
    current_s = str(current)

    # The agent always collects with store=True, so the current observation
    # is the LAST row. The previous observation is the row before it.
    # If the last row differs from current (collect failed / store=False),
    # the last row itself IS the previous observation.
    if rows and str(rows[-1]["value"]) == current_s:
        prev_rows = rows[:-1]
    else:
        prev_rows = rows
    previous = str(prev_rows[-1]["value"]) if prev_rows else None

    if previous is None:
        return {
            "product_id": product_id,
            "metric": metric,
            "window_days": days,
            "current": current_s,
            "previous": None,
            "change": "first",
            "data_points": len(rows),
            "reason": "无历史前值（首次观测或版本与此前一致），不触发版本告警",
        }

    comp = compare_versions(current_s, previous)
    return {
        "product_id": product_id,
        "metric": metric,
        "window_days": days,
        "current": current_s,
        "previous": previous,
        "change": comp["change"],
        "data_points": len(rows),
        "reason": comp["reason"],
    }


def _baseline_mean(values: list[Any]) -> float | None:
    """Mean of numeric values; None if none are numeric."""
    numeric = [v for v in values if isinstance(v, (int, float))]
    return sum(numeric) / len(numeric) if numeric else None


def detect_outliers(
    product_id: str,
    metric: str,
    days: int,
    current: float | None = None,
    contamination: float = 0.05,
) -> dict[str, Any]:
    """Statistical anomaly detection via Isolation Forest.

    Fits an Isolation Forest on the metric's history and flags points that
    sit outside the distribution's normal region. Unlike compare_metrics
    (fixed threshold around the mean), this adapts to the SHAPE of the
    history — robust to gradual drift, sensitive to shape anomalies.

    Args:
        product_id: product identifier.
        metric: metric name.
        days: lookback window in days.
        current: optional current value to classify against the fitted
            model (the most relevant call for monitoring).
        contamination: expected proportion of outliers in the history
            (Isolation Forest hyperparameter, default 0.05).

    Returns:
        {
            "product_id", "metric", "window_days",
            "fitted": bool,               # False if too few data points
            "data_points": int,
            "history_outliers": [...],    # values flagged as outliers
            "current_is_outlier": bool | None,
            "current": float | None,
            "reason": str                 # human-readable explanation
        }
    """
    db = helpers.get_db()
    rows = db.query_raw(product_id, metric, days)
    numeric = [r["value"] for r in rows if isinstance(r["value"], (int, float))]

    if len(numeric) < 10:
        # Isolation Forest needs enough samples to learn a shape.
        return {
            "product_id": product_id,
            "metric": metric,
            "window_days": days,
            "fitted": False,
            "data_points": len(numeric),
            "history_outliers": [],
            "current_is_outlier": None,
            "current": current,
            "reason": (
                f"需要至少 10 个历史数据点才能拟合 Isolation Forest，"
                f"当前只有 {len(numeric)} 个。"
            ),
        }

    from sklearn.ensemble import IsolationForest

    X = [[v] for v in numeric]
    model = IsolationForest(
        contamination=contamination, random_state=42, n_estimators=100
    )
    preds = model.fit_predict(X)  # 1 = inlier, -1 = outlier
    outliers = [v for v, p in zip(numeric, preds) if p == -1]

    current_is_outlier: bool | None = None
    if current is not None:
        current_is_outlier = bool(model.predict([[float(current)]])[0] == -1)

    return {
        "product_id": product_id,
        "metric": metric,
        "window_days": days,
        "fitted": True,
        "data_points": len(numeric),
        "history_outliers": outliers,
        "current_is_outlier": current_is_outlier,
        "current": current,
        "reason": (
            f"Isolation Forest 拟合完成（contamination={contamination}）。"
            f"历史离群点: {outliers or '无'}。"
            + (
                f"当前值 {current} 判定为离群。"
                if current_is_outlier
                else f"当前值 {current} 处于正常分布内。"
            )
        ),
    }


def predict_trend(
    product_id: str,
    metric: str,
    days: int,
    horizon: int = 7,
) -> dict[str, Any]:
    """Predict the next values of a metric via linear regression.

    Fits a linear trend on the metric's history and extrapolates
    `horizon` days ahead. Unlike compare_metrics (point deviation) or
    detect_outliers (shape anomaly), this gives EARLY WARNING for
    gradual deterioration — a slow decline that hasn't crossed the
    threshold yet.

    Args:
        product_id: product identifier.
        metric: metric name.
        days: lookback window in days.
        horizon: how many days ahead to predict (default 7).

    Returns:
        {
            "product_id", "metric", "window_days", "horizon",
            "fitted": bool,              # False if too few data points
            "data_points": int,
            "slope_per_day": float,      # rate of change per day
            "direction": "up" | "down" | "flat",
            "last_value": float,
            "predicted_value": float,    # value at `horizon` days from now
            "predicted_change_ratio": float,  # (predicted - last) / last
            "reason": str
        }
    """
    db = helpers.get_db()
    rows = db.query_raw(product_id, metric, days)
    numeric = [(r["value"], r["collected_at"]) for r in rows
               if isinstance(r["value"], (int, float))]

    if len(numeric) < 3:
        return {
            "product_id": product_id,
            "metric": metric,
            "window_days": days,
            "horizon": horizon,
            "fitted": False,
            "data_points": len(numeric),
            "slope_per_day": None,
            "direction": None,
            "last_value": None,
            "predicted_value": None,
            "predicted_change_ratio": None,
            "reason": (
                f"需要至少 3 个历史数据点做线性回归，当前只有 {len(numeric)} 个。"
            ),
        }

    from sklearn.linear_model import LinearRegression
    from datetime import datetime

    # X = days since first observation, y = value. Skip rows whose
    # collected_at is unparsable (defensive — stale test data may contain
    # invalid dates).
    parsed: list[tuple[float, float]] = []
    t0: datetime | None = None
    for value, ts in numeric:
        try:
            parsed_dt = datetime.fromisoformat(ts)
        except (ValueError, TypeError):
            continue
        if t0 is None:
            t0 = parsed_dt
        parsed.append(((parsed_dt - t0).days, float(value)))
    if len(parsed) < 3:
        return {
            "product_id": product_id,
            "metric": metric,
            "window_days": days,
            "horizon": horizon,
            "fitted": False,
            "data_points": len(numeric),
            "slope_per_day": None,
            "direction": None,
            "last_value": None,
            "predicted_value": None,
            "predicted_change_ratio": None,
            "reason": (
                f"需要至少 3 个可解析的历史数据点做线性回归，"
                f"当前 {len(numeric)} 个中有 {len(parsed)} 个可用。"
            ),
        }

    xs = [p[0] for p in parsed]
    ys = [p[1] for p in parsed]
    X = [[x] for x in xs]
    model = LinearRegression().fit(X, ys)
    slope = float(model.coef_[0])
    last_x = xs[-1]
    predicted = float(model.predict([[last_x + horizon]])[0])
    last_value = float(ys[-1])

    change_ratio = (predicted - last_value) / last_value if last_value else 0.0
    if slope > 0.001:
        direction = "up"
    elif slope < -0.001:
        direction = "down"
    else:
        direction = "flat"

    return {
        "product_id": product_id,
        "metric": metric,
        "window_days": days,
        "horizon": horizon,
        "fitted": True,
        "data_points": len(numeric),
        "slope_per_day": round(slope, 4),
        "direction": direction,
        "last_value": round(last_value, 4),
        "predicted_value": round(predicted, 4),
        "predicted_change_ratio": round(change_ratio, 4),
        "reason": (
            f"线性回归：日均{'上升' if direction == 'up' else '下降' if direction == 'down' else '持平'} "
            f"{abs(slope):.2f}。预测 {horizon} 天后为 {predicted:.2f} "
            f"（较当前 {last_value:.2f} 变化 {change_ratio:.2%}）。"
        ),
    }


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
            "name": "compare_version_change",
            "description": (
                "Deterministic version-change detection for GitHub release "
                "checks: compares the current version string against the "
                "PREVIOUS observation (get_baseline includes the current "
                "value, so it cannot detect an upgrade). Returns change: "
                "upgrade | downgrade | same | first | unknown. Mapping: "
                "upgrade -> info alert (version_upgrade), downgrade -> "
                "critical (version_drop), same/first -> no alert, unknown -> "
                "judge the two strings by inspection."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {
                        "type": "string",
                        "description": "Product identifier, e.g. github:vercel/next.js",
                    },
                    "metric": {
                        "type": "string",
                        "description": "Metric name, e.g. latest_version",
                    },
                    "days": {
                        "type": "integer",
                        "description": "Lookback window in days",
                    },
                    "current": {
                        "type": "string",
                        "description": "The just-collected version string, e.g. v16.3.2",
                    },
                },
                "required": ["product_id", "metric", "days", "current"],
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
    {
        "type": "function",
        "function": {
            "name": "detect_outliers",
            "description": (
                "Statistical anomaly detection with Isolation Forest. "
                "Flags history values and/or a current value that deviate "
                "from the distribution SHAPE (not just the mean). Use when "
                "the history has 10+ data points and the metric drifts "
                "gradually — complements compare_metrics."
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
                    "current": {
                        "type": "number",
                        "description": (
                            "Optional current value to classify as "
                            "outlier / inlier"
                        ),
                    },
                    "contamination": {
                        "type": "number",
                        "description": (
                            "Expected outlier ratio in history "
                            "(default 0.05)"
                        ),
                    },
                },
                "required": ["product_id", "metric", "days"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "predict_trend",
            "description": (
                "Predict a metric's value `horizon` days ahead via linear "
                "regression on its history. Use for EARLY WARNING: a "
                "gradual decline that hasn't crossed the threshold yet is "
                "caught by the trend, not by compare_metrics. Needs 3+ "
                "data points."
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
                    "horizon": {
                        "type": "integer",
                        "description": "Days ahead to predict (default 7)",
                    },
                },
                "required": ["product_id", "metric", "days"],
            },
        },
    },
]
