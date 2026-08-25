"""App Store 评分巡检场景模拟。

模拟 5 种情况，演示评分（0-5 数值指标）的监控判定：
    评分稳定 / 小幅下跌 / 评分暴跌（经典 critical 案例）/ 评分上升（allow_upward）/
    统计上下文。

运行：python scripts/demo/demo_appstore.py
（离线可跑：不调用真实 iTunes API，用同格式的观测数据模拟；
 每次运行重置独立的 data/demo.db，不碰真实监控库。）
"""

from __future__ import annotations

from _common import (
    collected,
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
from tools.baseline import compare_metrics, get_baseline, get_statistics

METRIC = "rating"
DAYS = 30
THRESHOLD = 0.1


def severity_for(comp: dict) -> str | None:
    if not comp["is_anomaly"]:
        return None
    return "critical" if comp["deviation_ratio"] > 0.3 else "warning"


def scenario_stable(db):
    """场景 1：评分稳定 → 不告警。"""
    scenario("场景 1：评分稳定  4.8 → 4.8 → 不告警")
    pid = "appstore:100001"
    seed_raw(db, pid, METRIC, [(4.8, iso_days_ago(10)), (4.8, iso_days_ago(6))])
    db.insert_raw(pid, METRIC, 4.8, iso_days_ago(0))
    collected(pid, METRIC, 4.8)
    b = get_baseline(pid, METRIC, DAYS)
    comp = compare_metrics(4.8, b["baseline_value"], threshold=THRESHOLD)
    show("compare_metrics", comp)
    judge(f"is_anomaly={comp['is_anomaly']}", "评分无波动 → 不创建告警")


def scenario_dip(db):
    """场景 2：明显下跌（偏离 12.6%）→ warning 告警。"""
    scenario("场景 2：明显下跌  4.8 → 4.0（-12.6%）→ warning 告警")
    pid = "appstore:100002"
    seed_raw(db, pid, METRIC, [(4.8, iso_days_ago(12)), (4.8, iso_days_ago(8)), (4.7, iso_days_ago(4))])
    db.insert_raw(pid, METRIC, 4.0, iso_days_ago(0))
    collected(pid, METRIC, 4.0)
    b = get_baseline(pid, METRIC, DAYS)
    comp = compare_metrics(4.0, b["baseline_value"], threshold=THRESHOLD)
    show("compare_metrics", comp)
    sev = severity_for(comp)
    judge(f"is_anomaly=True, deviation={comp['deviation_ratio']:.1%}", f"创建 {sev} 告警（rating_drop）")
    resp = create_alert(pid, sev, "评分明显下跌 4.8 → 4.0", alert_type="rating_drop")
    show("create_alert", resp)
    maybe_notify(pid, sev, "评分明显下跌 4.8 → 4.0", resp)


def scenario_collapse(db):
    """场景 3：评分暴跌（56%）→ critical 告警（经典严重回归案例）。"""
    scenario("场景 3：评分暴跌  4.8 → 2.1（-56%）→ critical 告警")
    pid = "appstore:100003"
    seed_raw(db, pid, METRIC, [(4.8, iso_days_ago(14)), (4.8, iso_days_ago(10)), (4.7, iso_days_ago(6))])
    db.insert_raw(pid, METRIC, 2.1, iso_days_ago(0))
    collected(pid, METRIC, 2.1)
    b = get_baseline(pid, METRIC, DAYS)
    comp = compare_metrics(2.1, b["baseline_value"], threshold=THRESHOLD)
    show("compare_metrics", comp)
    sev = severity_for(comp)
    judge(f"is_anomaly=True, deviation={comp['deviation_ratio']:.1%}", f"创建 {sev} 告警（rating_drop）")
    resp = create_alert(pid, sev, "评分暴跌 4.8 → 2.1（可能为重大质量事故）", alert_type="rating_drop")
    show("create_alert", resp)
    print("  [HITL] critical 告警在真实流水线中会暂停在 confirm 节点等人工确认（见 demo_agent_pipeline.py）")
    maybe_notify(pid, sev, "评分暴跌 4.8 → 2.1（可能为重大质量事故）", resp)


def scenario_improve(db):
    """场景 4：评分上升 → allow_upward=True 时不告警（改善不算异常）。"""
    scenario("场景 4：评分上升  4.0 → 4.8（+13.6%）→ allow_upward=True 不告警")
    pid = "appstore:100004"
    seed_raw(db, pid, METRIC, [(4.0, iso_days_ago(12)), (4.1, iso_days_ago(8)), (4.0, iso_days_ago(4))])
    db.insert_raw(pid, METRIC, 4.8, iso_days_ago(0))
    collected(pid, METRIC, 4.8)
    b = get_baseline(pid, METRIC, DAYS)
    comp_strict = compare_metrics(4.8, b["baseline_value"], threshold=THRESHOLD)
    comp_up = compare_metrics(4.8, b["baseline_value"], threshold=THRESHOLD, allow_upward=True)
    show("compare_metrics（默认，双向都查）", comp_strict)
    show("compare_metrics（allow_upward=True）", comp_up)
    judge(
        f"allow_upward=True → is_anomaly={comp_up['is_anomaly']}",
        "评分上升是改善 → 不创建告警；评分类指标建议用 allow_upward=True",
    )


def scenario_statistics(db):
    """场景 5：统计上下文（get_statistics）——判断评分是否有代表性。"""
    scenario("场景 5：统计上下文  get_statistics")
    pid = "appstore:100005"
    values = [4.8, 4.7, 4.8, 4.6, 4.8]
    seed_raw(db, pid, METRIC, [(v, iso_days_ago(10 - i)) for i, v in enumerate(values)])
    st = get_statistics(pid, METRIC, DAYS)
    show("get_statistics", st)
    judge("data_points / stddev 很小", "样本足够且评分稳定 → 基线可信，适合做偏差判定")


def main() -> None:
    db = fresh_db()
    section("App Store 评分巡检 —— 5 种场景模拟")
    print("说明：评分是 0-5 数值指标 → 走 get_baseline + compare_metrics 确定性比较；")
    print("     本脚本用与 iTunes 采集器同格式的观测模拟（离线可跑）。")

    scenario_stable(db)
    scenario_dip(db)
    scenario_collapse(db)
    scenario_improve(db)
    scenario_statistics(db)

    section("演示结束")
    print("告警数据已写入 data/demo.db 的 alerts 表（真实库 data/monitor.db 未被触碰）。")


if __name__ == "__main__":
    main()
