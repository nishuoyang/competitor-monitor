"""演示脚本共享工具。

提供：
- 独立的演示数据库（data/demo.db，每次运行前重置，不碰真实 data/monitor.db）
- 场景化的打印输出（section / scenario / show）
- 模拟 notify 节点的控制台推送（send_console_alert，无需配置 webhook 也能演示）

所有演示脚本直接调用项目的确定性工具（compare_version_change /
compare_metrics / create_alert / detect_outliers / predict_trend ...），
复现 Agent 决策路径中"LLM 调工具 → 看结果 → 按 prompt 规则创建告警"的每一步。
"""

from __future__ import annotations

import json
import os
import sys

# 把项目根目录加进 sys.path，保证从任何目录运行 `python scripts/demo/xxx.py` 都能 import
_PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

# 独立演示库：与 data/monitor.db 完全隔离
DEMO_DB_PATH = os.path.join(_PROJECT_ROOT, "data", "demo.db")

# Windows 旧控制台是 GBK，主动切成 UTF-8 减少中文乱码（显示问题，非逻辑问题）
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # pragma: no cover - 非 UTF-8 环境的兜底
    pass


def fresh_db():
    """重置为干净的演示数据库（data/demo.db），返回共享 Database 实例。"""
    from tools import helpers

    helpers.close_db()
    if os.path.exists(DEMO_DB_PATH):
        os.remove(DEMO_DB_PATH)
    import config

    config.DB_PATH = DEMO_DB_PATH
    return helpers.get_db()


def iso_days_ago(days: int) -> str:
    """返回距今 `days` 天的 ISO 时间字符串（用于构造 30 天窗口内的历史观测）。"""
    from datetime import datetime, timedelta

    return (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")


def seed_raw(db, product_id: str, metric: str, entries: list[tuple]) -> None:
    """把历史观测写入 raw_data，模拟历次巡检已入库的基线数据。

    Args:
        entries: [(value, collected_at), ...]，按时间从旧到新。
    """
    for value, ts in entries:
        db.insert_raw(product_id, metric, value, ts)


def section(title: str) -> None:
    """大标题分隔。"""
    print()
    print("=" * 76)
    print("  " + title)
    print("=" * 76)


def scenario(title: str) -> None:
    """场景标题分隔。"""
    print()
    print("-" * 76)
    print(f"■ {title}")
    print("-" * 76)


def show(label: str, obj) -> None:
    """以紧凑 JSON 打印一个对象（工具返回结果 / 采集结果等）。"""
    text = json.dumps(obj, ensure_ascii=False, default=str)
    print(f"  {label}: {text}")


def collected(product_id: str, metric: str, value) -> None:
    """模拟 collect_* 工具的结果展示（当前观测已按 store=True 写入 raw_data）。"""
    print(f"  [采集] {product_id} 最新 {metric} = {value!r}（已写入 raw_data）")


def judge(label: str, decision: str) -> None:
    """标注 Agent 依据 prompt 规则做出的决策。"""
    print(f"  [判定] {label} → {decision}")


def maybe_notify(product_id: str, severity: str, detail: str, resp: dict) -> None:
    """按 notify 节点的语义决定是否推送（与 _node_notify 一致）。

    - 新告警（created）→ 推送
    - 去重抑制且未升级（suppressed 且非 escalated）→ 跳过（已通知过）
    - 升级告警（escalated）→ 即使 suppressed 也重新推送
    """
    if resp.get("suppressed") and not resp.get("escalated"):
        print("  [通知] 跳过：去重窗口内已通知过（suppressed 且未升级），不再打扰")
        return
    console_notify(
        product_id,
        severity,
        detail,
        resp.get("alert_id"),
        escalated=bool(resp.get("escalated")),
        suppressed=bool(resp.get("suppressed")),
    )


def console_notify(
    product_id: str,
    severity: str,
    detail: str,
    alert_id: int | None = None,
    escalated: bool = False,
    suppressed: bool = False,
) -> None:
    """模拟 notify 节点的推送：复用 send_console_alert（无需 webhook）。

    与 agent/core.py 的 _notify() 构造相同的消息格式；
    webhook 未配置时这也是真实流水线的兜底通道。
    """
    from tools.notifier import send_console_alert

    parts = [
        "🚨 竞品监控告警",
        f"产品: {product_id}",
        f"级别: {severity}",
        f"详情: {detail}",
    ]
    if alert_id is not None:
        parts.append(f"告警ID: #{alert_id}")
    if escalated:
        parts.append("⚠️ [升级] 同类告警重复出现，已自动升级")
    if suppressed:
        parts.append("📋 此告警在去重窗口内已有记录")
    message = "\n".join(parts)
    print("  ── 通知推送（notify 节点）──")
    result = send_console_alert(message)
    show("  send_console_alert", result)
