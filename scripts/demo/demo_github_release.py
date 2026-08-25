"""GitHub Release（版本发布）巡检场景模拟。

模拟 8 种情况，逐步演示项目的确定性工具与告警流水线：
    版本升级 / 大版本升级 / 版本回退 / 版本无变化 / 首次观测 /
    特殊 tag 格式解析 / 24h 去重 / 重复告警升级。

运行：python scripts/demo/demo_github_release.py
（离线可跑，不调用真实 GitHub API，不依赖 LLM / API Key；
 每次运行重置独立的 data/demo.db，不碰真实监控库。）
"""

from __future__ import annotations

from _common import (
    collected,
    console_notify,
    fresh_db,
    iso_days_ago,
    judge,
    maybe_notify,
    scenario,
    section,
    seed_raw,
    show,
)
from tools.alert import create_alert
from tools.baseline import compare_version_change

METRIC = "latest_version"
DAYS = 30


def scenario_upgrade_patch(db):
    """场景 1：正常 patch 升级 → info 告警（版本升级也发消息）。"""
    scenario("场景 1：正常 patch 升级  v16.3.0 → v16.3.2  →  info 告警")
    pid = "github:demo/next.js"
    seed_raw(db, pid, METRIC, [("v16.3.0", iso_days_ago(14))])
    db.insert_raw(pid, METRIC, "v16.3.2", iso_days_ago(0))  # 本次采集（store=True）
    collected(pid, METRIC, "v16.3.2")
    r = compare_version_change(pid, METRIC, DAYS, "v16.3.2")
    show("compare_version_change", r)
    judge("change=upgrade", "按 prompt 规则 3：创建 info 级告警（version_upgrade）")
    resp = create_alert(pid, "info", "版本升级 v16.3.0 → v16.3.2", alert_type="version_upgrade")
    show("create_alert", resp)
    maybe_notify(pid, "info", "版本升级 v16.3.0 → v16.3.2", resp)


def scenario_upgrade_major(db):
    """场景 2：跨大版本升级 → info 告警。"""
    scenario("场景 2：大版本升级  v1.9.9 → v2.0.0  →  info 告警")
    pid = "github:demo/lib"
    seed_raw(db, pid, METRIC, [("v1.9.9", iso_days_ago(10))])
    db.insert_raw(pid, METRIC, "v2.0.0", iso_days_ago(0))
    collected(pid, METRIC, "v2.0.0")
    r = compare_version_change(pid, METRIC, DAYS, "v2.0.0")
    show("compare_version_change", r)
    judge("change=upgrade", "创建 info 级告警（version_upgrade）——升级本身值得关注")
    resp = create_alert(pid, "info", "大版本升级 v1.9.9 → v2.0.0", alert_type="version_upgrade")
    show("create_alert", resp)
    maybe_notify(pid, "info", "大版本升级 v1.9.9 → v2.0.0", resp)


def scenario_rollback(db):
    """场景 3：版本回退 → critical 告警（严重回归，走 HITL 门控）。"""
    scenario("场景 3：版本回退  v19.0.0 → v18.3.1  →  critical 告警")
    pid = "github:demo/react"
    seed_raw(db, pid, METRIC, [("v19.0.0", iso_days_ago(7))])
    db.insert_raw(pid, METRIC, "v18.3.1", iso_days_ago(0))
    collected(pid, METRIC, "v18.3.1")
    r = compare_version_change(pid, METRIC, DAYS, "v18.3.1")
    show("compare_version_change", r)
    judge("change=downgrade", "按 prompt 规则 3：创建 critical 级告警（version_drop）")
    resp = create_alert(pid, "critical", "版本回退 v19.0.0 → v18.3.1", alert_type="version_drop")
    show("create_alert", resp)
    print("  [HITL] critical 告警在真实流水线中会暂停在 confirm 节点等人工确认，")
    print("         确认后才推送（本脚本直接演示推送；完整 HITL 见 demo_agent_pipeline.py）")
    maybe_notify(pid, "critical", "版本回退 v19.0.0 → v18.3.1", resp)


def scenario_unchanged(db):
    """场景 4：版本无变化 → 不告警。"""
    scenario("场景 4：版本无变化  v16.3.2 → v16.3.2  →  不告警")
    pid = "github:demo/stable"
    seed_raw(db, pid, METRIC, [("v16.3.2", iso_days_ago(5)), ("v16.3.2", iso_days_ago(2))])
    db.insert_raw(pid, METRIC, "v16.3.2", iso_days_ago(0))
    collected(pid, METRIC, "v16.3.2")
    r = compare_version_change(pid, METRIC, DAYS, "v16.3.2")
    show("compare_version_change", r)
    judge("change=same", "按 prompt 规则 3：不创建告警（版本未变不重复打扰）")


def scenario_first_observation(db):
    """场景 5：首次观测（无历史基线）→ 不告警，仅入库。"""
    scenario("场景 5：首次观测（仓库刚接入监控）→  不告警")
    pid = "github:demo/new-repo"
    db.insert_raw(pid, METRIC, "v1.0.0", iso_days_ago(0))
    collected(pid, METRIC, "v1.0.0")
    r = compare_version_change(pid, METRIC, DAYS, "v1.0.0")
    show("compare_version_change", r)
    judge("change=first", "无历史前值，首次观测仅记录，不告警")


def scenario_messy_tags(db):
    """场景 6：特殊 tag 格式也能确定性比较（宽松语义化解析）。"""
    scenario("场景 6：特殊 tag 格式（包名前缀 / 分支式版本 / rc 预发布）")
    cases = [
        ("github:demo/langchain", [("1.5.3", iso_days_ago(9))], "langchain-core==1.6.0"),
        ("github:demo/django", [("stable/5.0.x", iso_days_ago(6))], "stable/5.1.x"),
        ("github:demo/dsh", [("dsh-v0.1.1-rc.1", iso_days_ago(3))], "dsh-v0.1.1-rc.2"),
    ]
    for pid, history, current in cases:
        seed_raw(db, pid, METRIC, history)
        db.insert_raw(pid, METRIC, current, iso_days_ago(0))
        r = compare_version_change(pid, METRIC, DAYS, current)
        show(f"{pid}  current={current}", r)
    print("  （结果均为 upgrade：解析器识别 '1.6.0' / '5.1' / '0.1.1-rc.2' 数值并按序比较）")


def scenario_dedup(db):
    """场景 7：24h 去重——同 product+type 短时间重复升级只发一次。"""
    scenario("场景 7：24h 去重  同产品两次升级（<24h）→ 第二次被抑制")
    pid = "github:demo/active"
    seed_raw(db, pid, METRIC, [("v1.0.0", iso_days_ago(8))])
    # 第一次巡检：v1.0.0 -> v1.1.0
    db.insert_raw(pid, METRIC, "v1.1.0", iso_days_ago(0))
    r1 = compare_version_change(pid, METRIC, DAYS, "v1.1.0")
    show("第一次 check → compare_version_change", r1)
    resp1 = create_alert(pid, "info", "版本升级 v1.0.0 → v1.1.0", alert_type="version_upgrade")
    show("create_alert", resp1)
    maybe_notify(pid, "info", "版本升级 v1.0.0 → v1.1.0", resp1)
    # 几小时后又发版：v1.1.0 -> v1.1.1（真实时间间隔 < 24h，触发去重）
    db.insert_raw(pid, METRIC, "v1.1.1", iso_days_ago(0))
    r2 = compare_version_change(pid, METRIC, DAYS, "v1.1.1")
    show("第二次 check → compare_version_change", r2)
    resp2 = create_alert(pid, "info", "版本升级 v1.1.0 → v1.1.1", alert_type="version_upgrade")
    show("create_alert", resp2)
    maybe_notify(pid, "info", "版本升级 v1.1.0 → v1.1.1", resp2)


def scenario_escalation(db):
    """场景 8：重复告警升级——critical 回退再次出现 → 追加 [重复确认] 并重新通知。"""
    scenario("场景 8：重复回退告警  critical 再次触发 → [重复确认] + 重新通知")
    pid = "github:demo/unstable"
    seed_raw(db, pid, METRIC, [("v2.0.0", iso_days_ago(5))])
    # 第一次回退
    db.insert_raw(pid, METRIC, "v1.9.9", iso_days_ago(0))
    r1 = compare_version_change(pid, METRIC, DAYS, "v1.9.9")
    show("第一次 check → compare_version_change", r1)
    resp1 = create_alert(pid, "critical", "版本回退 v2.0.0 → v1.9.9", alert_type="version_drop")
    show("create_alert", resp1)
    maybe_notify(pid, "critical", "版本回退 v2.0.0 → v1.9.9", resp1)
    # 又回退一档
    db.insert_raw(pid, METRIC, "v1.8.9", iso_days_ago(0))
    r2 = compare_version_change(pid, METRIC, DAYS, "v1.8.9")
    show("第二次 check → compare_version_change", r2)
    resp2 = create_alert(pid, "critical", "版本再次回退 v1.9.9 → v1.8.9", alert_type="version_drop")
    show("create_alert", resp2)
    maybe_notify(pid, "critical", "版本再次回退 v1.9.9 → v1.8.9", resp2)


def main() -> None:
    db = fresh_db()
    section("GitHub Release（版本发布）巡检 —— 8 种场景模拟")
    print("说明：历史观测模拟历次巡检已入库的数据；当前观测模拟 collect_latest_release")
    print("     写入 raw_data 后的状态；判定走 compare_version_change（确定性工具）。")

    scenario_upgrade_patch(db)
    scenario_upgrade_major(db)
    scenario_rollback(db)
    scenario_unchanged(db)
    scenario_first_observation(db)
    scenario_messy_tags(db)
    scenario_dedup(db)
    scenario_escalation(db)

    section("演示结束")
    print("告警数据已写入 data/demo.db 的 alerts 表（真实库 data/monitor.db 未被触碰）。")
    print("完整流水线（HITL 人工确认 + 通知节点）请运行 demo_agent_pipeline.py。")


if __name__ == "__main__":
    main()
