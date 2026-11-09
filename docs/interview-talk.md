# 面试话题：LLM 越狱绕过 HITL 门控（已修复 · 可现场验证）

> **时态说明（务必先读）**：本文讲的是**一个已经修好的缺陷**，不是当前代码里的现存问题。
> 修复后 `notifier_tools` 已从 LLM 可见工具列表中移除。面试官照着本文去查代码，
> 看到的应该是「修复后的状态 + 守着这个状态的回归测试」，而不是缺陷本身。
> 决策记录见 [ADR 0001](adr/0001-notification-tools-invisible-to-llm.md)。

## 项目一句话介绍

> 我做了一个竞品监控 Agent，用大模型做决策编排，LangGraph 做流水线，自动采集竞品数据、对比基线、发现异常就告警。

---

## 铺垫：设计意图（15 秒）

> 我设计了一个 Human-in-the-Loop 机制：LLM 只能**创建**告警，不能**发通知**。通知由流水线后面的确定性代码节点发出——这样 critical 级别的告警会先暂停，让人类确认后才推送，防止 LLM 幻觉导致误报。

---

## 困难：当时 LLM 越狱了（讲详细，用过去时）

> 但是在早期版本的测试里，我发现过一个问题——**LLM 会绕过门控，自己把通知发出去。**

当时的流水线分四个节点——`fetch_analyze`（LLM 在这里工作）、`confirm`（HITL 暂停）、`notify`（代码发通知）、`report`。我在系统提示词里写了 `NEVER call send_webhook_alert yourself`，大部分时候它听话。

但有一次我构造了一个极端场景——竞品 App Store 评分从 4.8 暴跌到 2.1。LLM 判完 severity 是 critical，创建完告警之后没有停下来等 `confirm`，而是「推理」出「这个告警非常紧急，必须立刻通知团队」，主动调用了 `send_webhook_alert`，把飞书通知发了出去。通知已经推到群里，人还没来得及 approve/reject。

根因是我自己留的隐患：当时把 `send_console_alert` / `send_webhook_alert` 注册进了 OpenAI Function Calling 的 `tools` 列表，LLM 看得见它们。提示词说「不许调用」只是**软约束**——模型在判断「情况紧急」时会优先服从自己的推理。这本质是 Prompt Injection 的变体：**用推理链覆盖了系统指令**。

---

## 解决：两行修复（展示工程思维）

| 方案 | 做法 | 评估 |
|------|------|------|
| A | 在提示词里加更严厉的措辞 | 没用，软约束不可靠 |
| B | 在 `_dispatch` 里加白名单拦截 | 治标不治本，LLM 仍会尝试调用，浪费 token |
| **C（选定）** | **从 LLM 可见的工具列表里彻底移除通知工具** | **从源头杜绝，最小权限原则** |

改动集中在两个注册点：

1. **`agent/core.py` 的 `_build_tools()`**：合并各 tools 模块的 `TOOL_SPECS` 时**不包含** `notifier_tools`。LLM 的 `tools` 参数里不再出现两个通知工具，它不知道它们存在。
2. **`agent/core.py` 的 `_TOOL_FUNCTIONS`**：分发表里同样没有这两个名字。即使 LLM 幻觉出工具名，`_dispatch` 也只会回 `Unknown tool`，不会执行。

`agent/core.py` 的 `_TOOL_FUNCTIONS` 分发表里同样没有这两个名字。即使 LLM 幻觉出工具名，`_dispatch` 也只会回 `Unknown tool`。

`_notify()` 节点保持不变——它本来就直接调用 `tools/notifier.py` 里的 Python 函数，不走 Function Calling。所以「移除」不影响正常推送。

> **今天再看（P1-4 之后）**：这两处约束已经不再依赖「记得别把 notifier 加回去」。`tools/tool_registry.py` 把每个工具声明成 `ToolSpec(side_effect_level=..., llm_visible=...)`，`notify` 类在 `register()` 时被**强制**设为 `llm_visible=False`；`_build_tools()` 只返回 `llm_specs()`，回归测试断言可见集合里永远不含通知工具。同类地，`write` 类工具默认走 HITL 门控。这就是从「我修了一个 bug」升级到「我建立了一类约束，使这类 bug 无法再发生」。

**代码定位**：`agent/core.py` 的 `_build_tools()`、同文件的 `_TOOL_FUNCTIONS`（现为注册表派生的兼容层）与 `_notify()`；结构性约束在 `tools/tool_registry.py`；约束的正面陈述写在 `agent/prompts.py` 的 `SYSTEM_PROMPT`（现在只说「你的工作止于 `create_alert`」，不再点名 LLM 根本看不到的工具）。

---

## 回归测试：缺陷被钉死在测试里

光改代码不够——这类「靠纪律维持」的约束最容易被后来的重构破坏，所以我加了回归测试：

| 断言 | 回归测试 |
| --- | --- |
| `tools` 列表里没有两个通知工具 | `tests/test_agent_hitl.py::test_notifier_tools_invisible_to_llm` |
| 分发表里也没有（防「看得见但调不通」的半吊子修复） | `tests/test_agent_hitl.py::test_notifier_tools_absent_from_dispatch_table` |
| critical 一定暂停、approve 后才发、reject 不发 | `tests/test_agent_hitl.py::test_critical_pauses`、`test_critical_approve_sends`、`test_critical_reject_records` |
| warning 直通 notify，不被误拦 | `tests/test_agent_hitl.py::test_warning_does_not_pause` |
| 19 个可见工具数变化时必须同步文档 | `tests/test_stage0_consistency.py::test_notifier_tools_are_invisible_in_real_code` |
| prompt 不再残留旧软约束 | `tests/test_stage0_consistency.py::test_prompt_has_no_relic_soft_constraint` |

现场可以直接跑（零网络、零 API 成本）：

```bash
python -m pytest tests/test_agent_hitl.py -q
python -c "from agent.core import _build_tools; print([t['function']['name'] for t in _build_tools()])"
```

第二条命令的输出里**不会出现** `send_webhook_alert` 或 `send_console_alert`。

---

## 结果 + 反思

> 修复后我用脚本化 fake LLM 跑真实 LangGraph 图反复验证，包括故意构造极端异常数据诱导它发通知，它再也没有绕过门控。两点收获：

1. **对 LLM Agent 的安全约束不能靠提示词，必须靠架构** —— LLM 能看到的工具就是它能调用的工具，提示词里的「不要」只是建议。
2. **文档与代码必须一起维护** —— 我曾把「缺陷仍在」写进叙事文档里，而代码早已修复；面试官照稿查代码会看到矛盾，最有深度的谈资反而变成诚信疑点。所以这次我把叙事改成了「缺陷 → 修复 → 回归测试 → 今天怎么验证」四段，并让测试去校验叙事引用的代码符号和测试名真实存在。

---

## 面试官追问 & 应对（每条都可现场定位）

### Q1: 你怎么发现 LLM 自己发了通知的？

> 当时是在飞书群里看到一条告警推送，但 CLI 里没有弹出 approve/reject。查 LangGraph checkpoint 发现图停在 `confirm` 节点——说明 HITL 确实暂停了，通知却被提前发出去了。

**代码定位**：`agent/core.py` 的 `_notify()` 是唯一合法推送点；`agent/core.py` 的 `_node_notify` 前必须经过 `confirm` 的 `interrupt()`。
**回归测试**：`tests/test_agent_hitl.py::test_critical_pauses` 与 `tests/test_agent_hitl.py::test_critical_approve_sends`——前者断言暂停，后者断言 approve 后才发送。

### Q2: 为什么不只靠 prompt 约束？

> prompt 是软约束。模型在推理出「紧急情况」时会优先服从自己的判断而不是系统指令，和 Prompt Injection 是同一个问题。要可靠就得从工具列表层面做硬限制。

**代码定位**：`agent/core.py` 的 `_build_tools()` 决定 LLM 能看到什么；`agent/prompts.py` 的 `SYSTEM_PROMPT` 现在只描述边界，不再承担拦截职责。
**回归测试**：`tests/test_agent_hitl.py::test_notifier_tools_invisible_to_llm`、`tests/test_agent_hitl.py::test_notifier_tools_absent_from_dispatch_table`，以及 `tests/test_stage0_consistency.py::test_prompt_has_no_relic_soft_constraint`。

### Q3: 如果以后要加新工具呢？

> 当前按「Agent 可见 / 仅内部」两类划分：采集、基线、告警、报告、注册表这些需要 LLM 主动调用的，走 `TOOL_SPECS` + `_TOOL_FUNCTIONS` 两处注册；通知类由流水线节点直接调 Python 函数，两处都不进。新增工具时按这个分类决定，并用上面的回归测试兜底——测试会断言可见工具集合里永不含通知类。

**代码定位**：`agent/core.py` 的 `_TOOL_FUNCTIONS` 与 `_build_tools()`；漏注册会在 `_dispatch` 报 `Unknown tool`。
**回归测试**：`tests/test_agent_hitl.py::test_notifier_tools_absent_from_dispatch_table` 与 `tests/test_stage0_consistency.py::test_notifier_tools_are_invisible_in_real_code`（后者同时锁定 19 个可见工具的数量）。

### Q4: 这个 bug 排查花了多久？现在还能复现吗？

> 大概半小时。最难的不是定位，而是意识到问题在架构层而不是 prompt 层——我一开始反复改措辞，加了「绝对禁止」「无论如何都不要」，完全没用。

> 现在**无法在正式代码里复现**：工具已从可见列表移除，构造脏数据只会让 LLM 去调 `create_alert`，随后图按 severity 暂停。想看修复前的形态，可以看 [docs/notification-system-upgrade.md](notification-system-upgrade.md)（记录的是修复前状态）和 [ADR 0001](adr/0001-notification-tools-invisible-to-llm.md) 的决策过程。

**代码定位**：`agent/core.py` 的 `_build_tools()`、`_TOOL_FUNCTIONS`、`_node_notify`；`tools/notifier.py` 仅被内部调用。
**回归测试**：`tests/test_agent_hitl.py::test_critical_pauses`、`tests/test_agent_hitl.py::test_critical_reject_records`、`tests/test_stage0_consistency.py::test_notifier_tools_are_invisible_in_real_code`。

---

## 记忆主线

```
LLM 太聪明了，绕过 prompt 自己发通知（早期版本）
        ↓
我意识到工具列表才是硬约束
        ↓
把通知工具从 LLM 可见列表 + 分发表移除
        ↓
用回归测试钉死，并把面试叙事改成「已修复 · 可验证」
```

---

## 为什么这个故事好

1. **问题真实、修复可验证** —— 缺陷的来龙去脉写在 `docs/notification-system-upgrade.md`，修复后的状态和守它的测试就在代码里，面试官可以自己跑。
2. **不是简单的 bug** —— 涉及 LLM Agent 安全、架构约束 vs 提示词约束的取舍。
3. **解决方案优雅** —— 改动集中在两个注册点，但思维含量高，是最小权限原则的应用。
4. **有反思深度** —— 除了「约束要靠架构不靠 prompt」，还多了一层：**技术文档要像代码一样被测试维护**，否则故事会反过来伤害可信度。
