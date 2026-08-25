"""完整 Agent 流水线演示（脚本化假 LLM，离线可跑）。

用脚本化的假 OpenAI 客户端驱动**真实的 langgraph 图**，展示端到端流程：
    fetch_analyze（ReAct 循环 + 真实工具执行）
      → 路由判定（确定性：有 critical 则暂停）
      → confirm（HITL 人工确认 interrupt / resume）
      → notify（真实通知节点，webhook 未配置时自动落到控制台）
      → report + eval_runs 落库

覆盖 4 个场景：
    1. GitHub 版本升级 info 告警 → 直通通知（无需人工）
    2. 价格暴跌 critical 告警 → HITL 暂停 → 批准 → 通知
    3. 价格暴跌 critical 告警 → HITL 暂停 → 拒绝 → 不通知
    4. 无异常巡检 → 不产生告警、不推送

运行：python scripts/demo/demo_agent_pipeline.py
（不需要 OPENAI_API_KEY、不访问网络；真实 LLM 版就是 main.py 的
 python main.py --repo ... --check，跑的是同一个图。）
"""

from __future__ import annotations

import json
import types

from _common import (
    fresh_db,
    iso_days_ago,
    scenario,
    section,
    seed_raw,
    show,
)
from agent.core import Agent
from tools.helpers import get_db

# --- 脚本化假 LLM ---------------------------------------------------------


class ScriptedClient:
    """按预写脚本依次发出 tool_calls，最后给一段最终回复。

    真实图会通过 _dispatch 执行脚本中每个工具对应的**真实函数**
    （collect / compare / create_alert ...），结果照常回填对话。
    """

    def __init__(self, steps: list[tuple[str, dict]]):
        self.steps = list(steps)

    class _Completions:
        def __init__(self, owner: "ScriptedClient"):
            self.owner = owner

        def create(self, **kwargs):
            if self.owner.steps:
                name, args = self.owner.steps.pop(0)
                call = {"name": name, "args": args}
                print(f"  [LLM 调用] {name}({json.dumps(args, ensure_ascii=False)})")
                msg = types.SimpleNamespace(
                    tool_calls=[
                        types.SimpleNamespace(
                            id="c1",
                            function=types.SimpleNamespace(
                                name=call["name"], arguments=json.dumps(call["args"])
                            ),
                        )
                    ],
                    model_dump=lambda call=call: {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "c1",
                                "type": "function",
                                "function": {
                                    "name": call["name"],
                                    "arguments": json.dumps(call["args"]),
                                },
                            }
                        ],
                    },
                )
            else:
                msg = types.SimpleNamespace(
                    tool_calls=None,
                    content="【检查报告】巡检完成，已生成报告。",
                    model_dump=lambda: {
                        "role": "assistant",
                        "content": "【检查报告】巡检完成，已生成报告。",
                        "tool_calls": None,
                    },
                )
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])

    @property
    def chat(self) -> types.SimpleNamespace:
        return types.SimpleNamespace(completions=self._Completions(self))


def build_agent(steps: list[tuple[str, dict]]) -> Agent:
    """真实 Agent 图 + 脚本化客户端（绕过 __init__ 的 API Key 校验）。"""
    agent = Agent.__new__(Agent)
    agent.model = "fake"
    agent.tools = []
    agent.client = ScriptedClient(steps)
    agent.approval_provider = None
    agent.graph = None  # 惰性编译：首次 run 时绑定当前 demo DB
    return agent


def run_pipeline(
    title: str,
    steps: list[tuple[str, dict]],
    user_message: str,
    resume_decision: bool | None = None,
) -> None:
    """跑一次完整图。resume_decision=True/False 模拟人工决策；None 表示无需暂停。"""
    scenario(title)
    print(f"  [任务] {user_message}")
    agent = build_agent(steps)
    answer, pending = agent.run(user_message)

    if pending:
        print(f"\n  [HITL] ⏸ 图暂停在 confirm 节点，{len(pending)} 条 critical 告警待人工确认：")
        for a in pending:
            print(f"         - #{a['alert_id']}  {a['product_id']}  [{a['severity']}]  {a['detail']}")
        decision = "approve（批准，推送通知）" if resume_decision else "reject（拒绝，不推送）"
        print(f"  [HITL] 人类决策 → {decision}")
        answer = agent.resume(bool(resume_decision))
    else:
        print("  [路由] 无 critical 告警 → 直通 notify（warning/info 自动推送）")

    print(f"  [最终答复] {answer}")
    summary = get_db().eval_summary(7)
    show("eval_runs（本次运行自动记录）", summary)
    print()


def scenario_github_upgrade_info(db) -> None:
    """场景 1：GitHub 版本升级 → info 告警 → 直通通知（不需要人工）。"""
    pid = "github:demo/next.js"
    seed_raw(db, pid, "latest_version", [("v16.3.0", iso_days_ago(14))])
    db.insert_raw(pid, "latest_version", "v16.3.2", iso_days_ago(0))  # 采集已入库
    steps = [
        ("compare_version_change",
         {"product_id": pid, "metric": "latest_version", "days": 30, "current": "v16.3.2"}),
        ("create_alert",
         {"product_id": pid, "severity": "info",
          "detail": "版本升级 v16.3.0 → v16.3.2", "alert_type": "version_upgrade"}),
    ]
    run_pipeline(
        "场景 1：GitHub 版本升级 → info 直通通知",
        steps,
        f"请对 {pid} 执行例行巡检：采集最新 release，升级/回退都要告警",
    )


def scenario_price_critical_approve(db) -> None:
    """场景 2：价格暴跌 critical → HITL 暂停 → 人工批准 → 推送。"""
    pid = "ecommerce:P9001"
    seed_raw(db, pid, "price", [(100.0, iso_days_ago(12)), (101.0, iso_days_ago(8)), (99.0, iso_days_ago(4))])
    db.insert_raw(pid, "price", 60.0, iso_days_ago(0))
    steps = [
        ("get_baseline", {"product_id": pid, "metric": "price", "days": 30}),
        ("compare_metrics", {"current": 60.0, "baseline": 100.0}),
        ("create_alert",
         {"product_id": pid, "severity": "critical",
          "detail": "价格暴跌 40%（基线 100 → 当前 60）", "alert_type": "price_drop"}),
    ]
    run_pipeline(
        "场景 2：价格暴跌 critical → HITL 批准 → 通知",
        steps,
        f"请对 {pid} 执行例行巡检：采集价格，与基线对比，异常则告警",
        resume_decision=True,
    )


def scenario_price_critical_reject(db) -> None:
    """场景 3：价格暴跌 critical → HITL 暂停 → 人工拒绝 → 不推送。"""
    pid = "ecommerce:P9002"
    seed_raw(db, pid, "price", [(100.0, iso_days_ago(12)), (101.0, iso_days_ago(8)), (99.0, iso_days_ago(4))])
    db.insert_raw(pid, "price", 55.0, iso_days_ago(0))
    steps = [
        ("get_baseline", {"product_id": pid, "metric": "price", "days": 30}),
        ("compare_metrics", {"current": 55.0, "baseline": 100.0}),
        ("create_alert",
         {"product_id": pid, "severity": "critical",
          "detail": "价格暴跌 45%（基线 100 → 当前 55）", "alert_type": "price_drop"}),
    ]
    run_pipeline(
        "场景 3：价格暴跌 critical → HITL 拒绝 → 不通知",
        steps,
        f"请对 {pid} 执行例行巡检：采集价格，与基线对比，异常则告警",
        resume_decision=False,
    )


def scenario_no_alert(db) -> None:
    """场景 4：无异常巡检 → 无告警、无推送。"""
    pid = "ecommerce:P9003"
    seed_raw(db, pid, "price", [(100.0, iso_days_ago(12)), (101.0, iso_days_ago(8)), (99.0, iso_days_ago(4))])
    db.insert_raw(pid, "price", 102.0, iso_days_ago(0))
    steps = [
        ("get_baseline", {"product_id": pid, "metric": "price", "days": 30}),
        ("compare_metrics", {"current": 102.0, "baseline": 100.0}),
    ]
    run_pipeline(
        "场景 4：无异常巡检 → 不告警、不推送",
        steps,
        f"请对 {pid} 执行例行巡检：采集价格，与基线对比，异常则告警",
    )


def main() -> None:
    db = fresh_db()
    # 演示必须离线：临时屏蔽真实 webhook URL，通知落到控制台兜底通道
    # （notifier 在调用时读 config，运行时改即刻生效；结束恢复原值）
    import config

    _orig = (config.FLYBOOK_WEBHOOK_URL, config.DINGTALK_WEBHOOK_URL)
    config.FLYBOOK_WEBHOOK_URL = ""
    config.DINGTALK_WEBHOOK_URL = ""

    section("完整 Agent 流水线演示（脚本化假 LLM + 真实 langgraph 图）")
    print("说明：为离线演示，用脚本化的假 OpenAI 客户端替代真实 LLM；")
    print("     工具执行、告警落库、HITL 门控、通知节点全部是真实代码。")
    print("     配置 OPENAI_API_KEY 后跑 main.py 的 --check，走的是同一个图。")

    try:
        scenario_github_upgrade_info(db)
        scenario_price_critical_approve(db)
        scenario_price_critical_reject(db)
        scenario_no_alert(db)
    finally:
        config.FLYBOOK_WEBHOOK_URL, config.DINGTALK_WEBHOOK_URL = _orig

    section("演示结束")
    print("告警与通知审计已写入 data/demo.db（alerts / notification_logs / eval_runs 表）。")


if __name__ == "__main__":
    main()
