"""电商价格巡检场景模拟。

模拟 7 种情况，覆盖价格监控的完整工具链：
    确定性模拟采集 / 正常波动 / 涨价 / 暴跌 / 重复告警升级 /
    统计离群检测（Isolation Forest）/ 趋势预测（线性回归早期预警）。

运行：python scripts/demo/demo_price.py
（离线可跑：ecommerce_demo 是确定性模拟源，不需要真实价格端点；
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
from tools.baseline import compare_metrics, detect_outliers, get_baseline, get_statistics, predict_trend
from tools.collector import collect_product_price

METRIC = "price"
DAYS = 30
THRESHOLD = 0.1  # 与 config.THRESHOLD_RATIO 一致


def severity_for(comp: dict) -> str | None:
    """确定性 severity 映射（演示用，等价于 prompt 规则 3 的量级判断）。

    is_anomaly=False -> None（不告警）；偏离 >30% -> critical；其余 -> warning。
    """
    if not comp["is_anomaly"]:
        return None
    return "critical" if comp["deviation_ratio"] > 0.3 else "warning"


def scenario_demo_collector(db):
    """场景 1：确定性模拟采集（ecommerce_demo）——同一 SKU 每次采集值一致。"""
    scenario("场景 1：确定性模拟采集  collect_product_price(source='demo')")
    obs1 = collect_product_price("P1001", source="demo")
    obs2 = collect_product_price("P1001", source="demo")
    show("第一次采集", obs1)
    show("第二次采集", obs2)
    judge(
        "两次采集值相同",
        "ecommerce_demo 按 (sku, 日期) 做种子随机游走 → 同一天值确定、跨进程可复现，"
        "适合构建稳定基线",
    )
    print("  （该观测已写入 raw_data，price 为数值指标 → 走 compare_metrics 数值比较）")


def scenario_normal(db):
    """场景 2：正常波动（偏离 < 阈值 10%）→ 不告警。"""
    scenario("场景 2：正常波动  当前 104（+3%）→ 不告警")
    pid = "ecommerce:P2001"
    seed_raw(db, pid, METRIC, [(100.0, iso_days_ago(10)), (100.0, iso_days_ago(8)), (100.0, iso_days_ago(5))])
    db.insert_raw(pid, METRIC, 104.0, iso_days_ago(0))
    collected(pid, METRIC, 104.0)
    b = get_baseline(pid, METRIC, DAYS)
    show("get_baseline", b)
    comp = compare_metrics(104.0, b["baseline_value"], threshold=THRESHOLD)
    show("compare_metrics", comp)
    judge(
        f"is_anomaly={comp['is_anomaly']}",
        "偏离 3% < 10% 阈值 → 不创建告警（注：基线均值含本次采集值 104，故偏离 3% 而非 4%"
        "——这是 get_baseline 的真实行为，价格/评分类数值比较均如此）",
    )


def scenario_price_up(db):
    """场景 3：涨价偏离 14.3% → warning 告警。"""
    scenario("场景 3：涨价  +14.3% → warning 告警")
    pid = "ecommerce:P2002"
    seed_raw(db, pid, METRIC, [(100.0, iso_days_ago(12)), (100.0, iso_days_ago(9)), (100.0, iso_days_ago(6))])
    db.insert_raw(pid, METRIC, 120.0, iso_days_ago(0))
    collected(pid, METRIC, 120.0)
    b = get_baseline(pid, METRIC, DAYS)
    comp = compare_metrics(120.0, b["baseline_value"], threshold=THRESHOLD)
    show("compare_metrics", comp)
    sev = severity_for(comp)
    judge(f"is_anomaly=True, deviation={comp['deviation_ratio']:.1%}", f"创建 {sev} 告警（price_spike）")
    resp = create_alert(pid, sev, f"价格暴涨（基线均值 {b['baseline_value']:.1f} → 当前 120，偏离 14.3%）", alert_type="price_spike")
    show("create_alert", resp)
    maybe_notify(pid, sev, f"价格暴涨（基线均值 {b['baseline_value']:.1f} → 当前 120，偏离 14.3%）", resp)


def scenario_price_crash(db):
    """场景 4：暴跌偏离 33.3% → critical 告警（严重回归，走 HITL 门控）。"""
    scenario("场景 4：暴跌  -33.3% → critical 告警")
    pid = "ecommerce:P2003"
    seed_raw(db, pid, METRIC, [(100.0, iso_days_ago(12)), (100.0, iso_days_ago(9)), (100.0, iso_days_ago(6))])
    db.insert_raw(pid, METRIC, 60.0, iso_days_ago(0))
    collected(pid, METRIC, 60.0)
    b = get_baseline(pid, METRIC, DAYS)
    comp = compare_metrics(60.0, b["baseline_value"], threshold=THRESHOLD)
    show("compare_metrics", comp)
    sev = severity_for(comp)
    judge(f"is_anomaly=True, deviation={comp['deviation_ratio']:.1%}", f"创建 {sev} 告警（price_drop）")
    resp = create_alert(pid, sev, f"价格暴跌（基线均值 {b['baseline_value']:.1f} → 当前 60，偏离 33.3%）", alert_type="price_drop")
    show("create_alert", resp)
    print("  [HITL] critical 告警在真实流水线中会暂停在 confirm 节点等人工确认（见 demo_agent_pipeline.py）")
    maybe_notify(pid, sev, f"价格暴跌（基线均值 {b['baseline_value']:.1f} → 当前 60，偏离 33.3%）", resp)


def scenario_escalation(db):
    """场景 5：重复告警升级——warning 在 24h 内再次出现 → 自动升 critical。"""
    scenario("场景 5：重复告警升级  同产品 price_drop 24h 内再次出现 → warning 升 critical")
    pid = "ecommerce:P2004"
    seed_raw(db, pid, METRIC, [(100.0, iso_days_ago(15)), (101.0, iso_days_ago(12))])
    # 第一次：小跌 15% -> warning
    db.insert_raw(pid, METRIC, 85.0, iso_days_ago(0))
    b1 = get_baseline(pid, METRIC, DAYS)
    c1 = compare_metrics(85.0, b1["baseline_value"], threshold=THRESHOLD)
    show("第一次 compare_metrics", c1)
    r1 = create_alert(pid, "warning", "价格下跌 15%（基线 100 → 85）", alert_type="price_drop")
    show("第一次 create_alert", r1)
    maybe_notify(pid, "warning", "价格下跌 15%（基线 100 → 85）", r1)
    # 几小时后再次下跌（真实时间间隔 < 24h）-> 触发升级
    db.insert_raw(pid, METRIC, 82.0, iso_days_ago(0))
    b2 = get_baseline(pid, METRIC, DAYS)
    c2 = compare_metrics(82.0, b2["baseline_value"], threshold=THRESHOLD)
    show("第二次 compare_metrics", c2)
    r2 = create_alert(pid, "warning", "价格继续下跌（基线 100 → 82）", alert_type="price_drop")
    show("第二次 create_alert", r2)
    judge("escalated=True, current_severity=critical", "重复出现是真实问题的信号 → 自动升级并重新通知")
    maybe_notify(pid, r2.get("current_severity", "warning"), "价格继续下跌（基线 100 → 82）", r2)


def scenario_outliers(db):
    """场景 6：统计离群检测（Isolation Forest）——10+ 数据点拟合分布形状。"""
    scenario("场景 6：统计离群检测  detect_outliers（Isolation Forest）")
    pid = "ecommerce:P2005"
    base = 100.0
    for i in range(15):
        seed_raw(db, pid, METRIC, [(base + (i % 3), iso_days_ago(15 - i))])
    seed_raw(db, pid, METRIC, [(200.0, iso_days_ago(1))])  # 历史尖峰
    show("历史离群判定 current=101", detect_outliers(pid, METRIC, DAYS, current=101.0))
    show("历史离群判定 current=200", detect_outliers(pid, METRIC, DAYS, current=200.0))
    print("  （对比阈值法：Isolation Forest 捕捉的是分布“形状”的异常，不只看偏离均值多少）")


def scenario_trend(db):
    """场景 7：趋势预测（线性回归）——渐进下跌在跌破阈值前提前预警。"""
    scenario("场景 7：趋势预测  predict_trend —— 渐进下跌的早期预警")
    pid = "ecommerce:P2006"
    for i in range(15):
        seed_raw(db, pid, METRIC, [(100.0 - i * 2.0, iso_days_ago(15 - i))])
    tr = predict_trend(pid, METRIC, DAYS, horizon=7)
    show("predict_trend", tr)
    st = get_statistics(pid, METRIC, DAYS)
    show("get_statistics（上下文）", st)
    judge(
        f"direction={tr['direction']}",
        "每天只跌 2%（单日远低于 10% 阈值），但趋势持续下行 → 用趋势做提前预警，"
        "等跌破阈值再告警就晚了",
    )


def main() -> None:
    db = fresh_db()
    section("电商价格巡检 —— 7 种场景模拟")
    print("说明：价格是数值指标 → 走 get_baseline + compare_metrics 确定性数值比较；")
    print("     采集源 ecommerce_demo 为确定性模拟（无网络）。")

    scenario_demo_collector(db)
    scenario_normal(db)
    scenario_price_up(db)
    scenario_price_crash(db)
    scenario_escalation(db)
    scenario_outliers(db)
    scenario_trend(db)

    section("演示结束")
    print("告警数据已写入 data/demo.db 的 alerts 表（真实库 data/monitor.db 未被触碰）。")


if __name__ == "__main__":
    main()

