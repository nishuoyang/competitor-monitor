"""P1-5: 采集观测入库前的确定性质量闸门。

远端数据不可信：负价格、缺失值、量级跳变都会制造假 critical 告警。
校验失败时拒绝入库并写 ``data_quality`` 留痕，而不是静默丢弃。
"""

from __future__ import annotations

import logging
from typing import Any

from tools.helpers import get_db

logger = logging.getLogger(__name__)

# A single observation may not jump by more than this ratio vs the last one.
MAX_JUMP_RATIO = 5.0


def validate_observation(
    obs: dict[str, Any],
    *,
    previous: float | None = None,
    max_jump_ratio: float = MAX_JUMP_RATIO,
    store_quality: bool = True,
) -> tuple[bool, str]:
    """Return ``(is_valid, reason)`` for one collected observation.

    Numeric values must be non-negative; a jump larger than
    ``max_jump_ratio`` vs the previous observation is treated as bad data
    rather than a genuine anomaly. Non-numeric observations (version
    strings, etc.) only need to be present and non-empty.
    """
    product_id = obs.get("product_id")
    metric = obs.get("metric")
    value = obs.get("value")

    reason = ""
    if value is None:
        reason = "观测值缺失"
    elif isinstance(value, bool):
        reason = "布尔值不是合法观测"
    elif isinstance(value, (int, float)):
        if value < 0:
            reason = "负值超出允许范围（负价格/负评分属坏数据）"
        elif previous is not None and isinstance(previous, (int, float)) and previous > 0:
            ratio = abs(float(value) - float(previous)) / float(previous)
            if ratio > max_jump_ratio:
                reason = f"相邻观测跳变 {ratio:.1%} 超过 {max_jump_ratio:.0%} 阈值"
    elif isinstance(value, str) and not value.strip():
        reason = "字符串观测为空"

    if not reason:
        return True, "ok"

    logger.warning("data_quality rejected %s/%s: %s", product_id, metric, reason)
    if store_quality:
        try:
            get_db().insert_data_quality(
                product_id=product_id,
                metric=metric,
                value=value,
                status="rejected",
                reason=reason,
            )
        except Exception as exc:  # noqa: BLE001 — quality tracing is best-effort
            logger.error("data_quality trace write failed: %s", exc)
    return False, reason


def last_numeric_value(product_id: str, metric: str) -> float | None:
    """Most recent numeric observation, for jump detection."""
    from tools.helpers import get_db

    rows = get_db().query_raw(product_id, metric, 30, limit=1)
    if not rows:
        return None
    value = rows[-1].get("value")
    return float(value) if isinstance(value, (int, float)) else None
