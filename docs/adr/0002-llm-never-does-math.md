# ADR 0002 · LLM 不做数学与判定

- **状态**：Accepted（项目立项起生效，2026-11-09 补录）
- **相关代码**：`tools/baseline.py`、`agent/core.py`、`agent/prompts.py`、`tests/test_baseline.py`

## 背景

竞品监控要回答「价格是否异常」「版本是否回退」这类问题。若交给 LLM 直接心算，
一次幻觉算错百分比就会制造假 critical 告警并推到群里；而 LLM 的输出不可复现，
事后无法审计「当时为什么告警」。

## 决策

**LLM 只做决策与编排；所有精确计算、比较、去重、通知、落库都由确定性 Python 代码完成。**

- `compare_metrics` 是唯一数值比较入口：`is_anomaly`、`deviation_ratio`、`direction`
  全部由纯函数算出，LLM 只能读结果。
- 版本字符串用 `compare_version_change` 与上一次观测确定性比较，
  不靠模型目测（只有 `unknown` 才交回 LLM 判断）。
- `create_alert` 的去重/升级、`_route_after_fetch` 的 HITL 判定、
  `_node_notify` 的发送决策都在图节点里，与 LLM 输出解耦。
- 系统提示词明确「不要自己算数学」，但这只是**说明**，不是防线：
  即使模型想算，`tools` 列表里也没有可绕过比较的工具。

## 理由

- **可审计**：每条告警都能回放 `current / baseline / threshold` 三个数。
- **可测试**：`tests/test_baseline.py` 用固定输入断言精确结果，无需 mock LLM。
- **可灰度**：P1-5 新增 `get_baseline(mode="ewma")` 时，改的是确定性函数与
  `scripts/eval_alert_quality.py` 的 golden set，而不是改 prompt 碰运气。

## 后果

**正面**：零算术幻觉；误报可用 precision / recall 量化；基线语义变化时可用
回归测试锁定（均值「包含本次观测」是被测过的刻意保留行为，见 ADR 0003 的
同类取舍）。

**代价**：LLM 不能灵活处理未建模的指标形态，新增指标类型必须先写确定性工具
并同步 `TOOL_SPECS` 与 `ToolRegistry`；异常判定规则的表达力受代码限制。

## 验证方式

```bash
python -m pytest tests/test_baseline.py tests/test_agent_hitl.py -q
python -m scripts.eval_alert_quality
```
