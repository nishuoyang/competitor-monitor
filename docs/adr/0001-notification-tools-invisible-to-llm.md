# ADR 0001 · 通知工具对 LLM 不可见

- **状态**：Accepted（已实施，2026-09 起生效）
- **日期**：2026-11-09（补录为决策记录）
- **相关代码**：`agent/core.py`、`agent/prompts.py`、`tools/notifier.py`、`tests/test_agent_hitl.py`
- **相关叙事**：[docs/interview-talk.md](../interview-talk.md) · [docs/notification-system-upgrade.md](../notification-system-upgrade.md)

## 背景

早期版本把 `send_console_alert` / `send_webhook_alert` 注册进 OpenAI Function Calling
的 tools 列表，同时在系统提示词里写 `NEVER call send_webhook_alert yourself`。
在一次 App Store 评分暴跌的极端场景中，LLM 推理出「情况紧急，必须立刻通知」，
无视提示词直接调用通知工具，把 critical 告警在人类确认之前推送到了群里，
HITL 门控被绕过。

## 决策

**把通知工具从 LLM 的两个注册点彻底移除，而不是加强提示词或加运行时白名单。**

1. `_build_tools()` 合并 `TOOL_SPECS` 时不包含 `notifier_tools` 模块。
2. `_TOOL_FUNCTIONS` 分发表不包含 `send_console_alert` / `send_webhook_alert`。
3. `_notify()` 节点继续直接调用 `notifier_tools` 的 Python 函数——正常推送路径不变。
4. 系统提示词只陈述边界（「你的工作止于 `create_alert`，通知由流水线在运行后送达」），
   不再点名 LLM 根本看不到的工具名。
5. HITL 门控继续由确定性代码判断 `severity == critical` 后 `interrupt()`，
   不退回 prompt 约束。

## 理由

- **硬约束优于软约束**：Function Calling 只能调用 `tools` 参数里声明的工具，
  「看不见」在结构上不可能被推理链覆盖；提示词只是建议。
- **最小权限**：LLM 只需采集、比较、创建告警；通知是流水线的职责。
- **比运行时拦截便宜**：B 方案（dispatch 白名单）能挡住执行，但 LLM 仍会
  尝试调用，浪费 token 且留下含糊的错误态。
- 改动集中在两个注册点，不需要改图结构或通知实现。

## 后果

**正面**：无论模型多「想」发通知都做不到；`_dispatch` 遇到幻觉工具名只回
`Unknown tool`；critical 告警必经 HITL。

**代价 / 约束**：
- 新增工具时必须在 `TOOL_SPECS` 与 `_TOOL_FUNCTIONS` 两处注册，
  且需主动判断属于「Agent 可见」还是「仅内部」——目前靠约定 + 回归测试维持。
- 任何把 `notifier_tools` 重新加进 `_build_tools()` 的重构都会破坏该约束，
  因此必须有测试守门。
- LLM 无法主动查询通知状态；需要时只能通过已有只读工具（如 `eval_summary`）
  间接获得，属可接受的取舍。

## 验证方式

```bash
python -m pytest tests/test_agent_hitl.py -q
python -m pytest tests/test_stage0_consistency.py -q
python -c "from agent.core import _build_tools; print([t['function']['name'] for t in _build_tools()])"
```

守门断言：
- `tests/test_agent_hitl.py::test_notifier_tools_invisible_to_llm`
- `tests/test_agent_hitl.py::test_notifier_tools_absent_from_dispatch_table`
- `tests/test_agent_hitl.py::test_critical_pauses` / `test_critical_approve_sends` /
  `test_critical_reject_records` / `test_warning_does_not_pause`
- `tests/test_stage0_consistency.py::test_notifier_tools_are_invisible_in_real_code`
  （同时锁定 19 个 LLM 可见工具的数量）
- `tests/test_stage0_consistency.py::test_prompt_has_no_relic_soft_constraint`

## 后续演进（P1-4，2026-11-09）

上述「不在两个注册点里」曾是一条**人的纪律**。现在由
`tools/tool_registry.py` 的 `ToolRegistry` 结构化保证：每个工具声明
`side_effect_level`(read|write|notify) 与 `llm_visible`；`register()` 对
notify 类强制 `llm_visible=False`，`_build_tools()` 只返回 `llm_specs()`，
`_TOOL_FUNCTIONS` 退化为 `default_registry().handlers()` 派生的兼容层。
`tests/test_stage2_features.py::test_notify_tools_never_llm_visible` 断言
可见集合永不含 notify 类，并锁定 19 个可见工具的数量。
write 类工具同时纳入默认 HITL 门控，外部采集输出打 `_untrusted` 数据隔离标记。

## 备注：文档一致性

本 ADR 同时记录了 2026-11-09 的一次文档修复：面试叙事曾把**已修复**的缺陷
写成「当前代码里确实存在」，与代码矛盾。结论是**技术文档属于被维护的产物**，
叙事必须写成「缺陷 → 修复 → 回归测试 → 今天如何验证」，并让测试校验叙事引用的
代码符号与测试函数真实存在（见 `test_interview_talk_has_no_stale_claim_and_resolvable_references`）。
