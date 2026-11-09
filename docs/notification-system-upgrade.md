# 通知系统升级报告

## 背景

在一次代码审查中，发现了通知系统存在多个严重和中等级别的问题。本次升级修复了 2 个 P0 级安全漏洞、2 个 P1 级功能缺陷、2 个 P2 级体验问题和 1 个 P3 级潜在风险。

---

## P0-1：LLM 绕过 HITL 门控 ⛔

### 问题描述

**严重级别：P0 - 安全漏洞**

> 以下「问题描述」描述的是**修复前**的状态。修复后的代码见 `agent/core.py` 的 `_build_tools()`，决策记录见 `docs/adr/0001-notification-tools-invisible-to-llm.md`。

修复前，`send_webhook_alert` 和 `send_console_alert` 工具被注册到 LLM 的 tools 列表中。虽然系统提示词明确禁止 LLM 调用这些工具，但这只是"软约束"——LLM 在推理出"情况紧急"时，可能无视提示词直接调用通知工具，**完全绕过 HITL（Human-in-the-Loop）人工确认机制**。

**攻击场景**：
1. Agent 检测到 critical 级别异常（如竞品价格暴跌 50%）
2. LLM 创建告警后，本应等待人工确认
3. 但 LLM 推理："这是紧急事件，必须立即通知团队"
4. LLM 直接调用 `send_webhook_alert`，通知已发送到飞书/钉钉
5. HITL 门控被完全绕过，人工确认流程失效

**根因**：依赖提示词约束 LLM 行为，而非架构层面的硬限制。

### 修复方案

**核心思路**：最小权限原则——LLM 只看到它需要的工具。

**代码改动**：

```python
# agent/core.py - _build_tools()
def _build_tools() -> list[dict[str, Any]]:
    """Merge tool specifications from all tool modules.
    
    notifier_tools is intentionally excluded — notification tools must NOT
    be visible to the LLM. The pipeline's notify node calls them directly
    as Python functions, so the LLM can never bypass the HITL gate.
    """
    specs: list[dict[str, Any]] = []
    for module in (
        collector_tools,
        baseline_tools,
        alert_tools,
        # notifier_tools,  # ← 移除：LLM 不应看到通知工具
        report_tools,
        eval_tools,
        registry_tools,
    ):
        specs.extend(module.TOOL_SPECS)
    return specs

# agent/core.py - _TOOL_FUNCTIONS
_TOOL_FUNCTIONS: dict[str, Callable[..., Any]] = {
    # ... 其他工具 ...
    # send_console_alert / send_webhook_alert are NOT registered here.
    # They are internal-only — called directly by _notify(), never exposed
    # to the LLM via Function Calling (prevents HITL bypass).
}
```

**为什么有效**：
- LLM 的 Function Calling 只能调用 tools 列表中声明的工具
- 通知工具不在列表中，LLM **根本不知道它们存在**
- `_notify()` 节点直接调用 Python 函数 `notifier_tools.send_webhook_alert()`，不走 Function Calling 分发表
- 这是架构层面的硬限制，不依赖 LLM "听话"

### 验证方式

```python
# 验证通知工具不在 LLM 可见的工具列表中
from agent.core import _build_tools
tool_names = [t['function']['name'] for t in _build_tools()]
assert 'send_webhook_alert' not in tool_names
assert 'send_console_alert' not in tool_names
```

---

## P0-2：升级后 Severity 未同步 ⛔

### 问题描述

**严重级别：P0 - 安全漏洞**

当告警被去重升级（warning → critical）时，数据库中的 severity 被更新，但路由判断仍使用 LLM 原始传入的 severity（warning），导致升级后的 critical 告警**跳过 HITL 人工确认**。

**攻击场景**：
1. 第一天：LLM 检测到异常，severity=warning，自动发送通知（warning 不需要人工确认）
2. 第二天：同一异常再次出现，LLM 仍判定 severity=warning
3. `create_alert` 内部检测到重复，升级为 critical（更新数据库）
4. 但 `_last_created_alert` 提取的 `pending_alert` 中 severity 仍是 "warning"
5. 路由节点看到 warning，跳过 confirm 节点，直接发送通知
6. **升级后的 critical 告警没有经过人工确认**

**根因**：`_last_created_alert` 只合并了 `alert_id`、`suppressed`、`escalated`，但没有同步升级后的 `severity`。

### 修复方案

**核心思路**：让 `create_alert` 返回升级后的实际 severity，并在路由判断前同步到 `pending_alert`。

**代码改动**：

```python
# tools/alert.py - create_alert()
def create_alert(...):
    # ... 去重检测 ...
    dup = db.find_recent_alert(product_id, alert_type, window)
    if dup is not None:
        escalated = _escalate_if_repeated(db, dup, severity)
        # When escalated, surface the ACTUAL current severity so the
        # routing gate sees the real level (not the stale LLM-supplied one).
        current_severity = "critical" if escalated else dup["severity"]
        return {
            "alert_id": dup["id"],
            "created": False,
            "suppressed": True,
            "existing_alert_id": dup["id"],
            "escalated": escalated,
            "current_severity": current_severity,  # ← 新增：实际 severity
            "reason": "...",
        }
    # ... 正常创建 ...

# agent/core.py - _last_created_alert() → _all_created_alerts()
def _all_created_alerts(messages):
    # ... 遍历 tool_calls ...
    if last_result:
        alert["alert_id"] = last_result.get("alert_id")
        alert["suppressed"] = last_result.get("suppressed", False)
        alert["escalated"] = last_result.get("escalated", False)
        # Sync severity when escalated in the DB — the LLM may have passed
        # "warning" but the DB upgraded to "critical".
        if last_result.get("escalated") and "current_severity" in last_result:
            alert["severity"] = last_result["current_severity"]  # ← 新增：同步 severity
    return alert
```

**为什么有效**：
- `create_alert` 返回 `current_severity`，反映数据库中的实际级别
- `_all_created_alerts` 检测到 `escalated=True` 时，用 `current_severity` 覆盖 LLM 传入的 severity
- 路由节点看到的是升级后的 "critical"，正确进入 confirm 节点

### 验证方式

```python
# 创建第一个告警
r1 = create_alert("github:test/repo", "warning", "first", "version_drop")
assert r1["created"] is True

# 创建重复告警，触发升级
r2 = create_alert("github:test/repo", "warning", "second", "version_drop")
assert r2["suppressed"] is True
assert r2["escalated"] is True
assert r2["current_severity"] == "critical"  # ← 验证升级后的 severity

# 验证 _all_created_alerts 同步 severity
alerts = Agent._all_created_alerts([...])
assert alerts[0]["severity"] == "critical"  # ← 从 "warning" 升级为 "critical"
```

---

## P1-1：多条告警支持 🚨

### 问题描述

**严重级别：P1 - 功能缺陷**

当前实现只跟踪最后一次 `create_alert` 调用。如果一次巡检中 LLM 对多个产品各创建了一条告警（如同时监控 react 和 vue），**只有最后一条进入 `pending_alert`**，前面的告警被吞掉。

**影响场景**：
1. Agent 同时监控 `github:facebook/react` 和 `github:vuejs/vue`
2. 两个仓库都有异常，LLM 创建两条告警
3. `_last_created_alert` 只保留最后一条
4. 如果第一条是 critical，第二条是 warning，critical 告警被漏掉

**根因**：`_last_created_alert` 每次遇到 `create_alert` 调用都覆盖 `last_args`，只保留最后一条。

### 修复方案

**核心思路**：将 `pending_alert: dict | None` 改为 `pending_alerts: list[dict]`，收集所有告警。

**代码改动**：

```python
# agent/core.py - AgentState
class AgentState(TypedDict, total=False):
    # ... 其他字段 ...
    pending_alerts: list[dict[str, Any]]  # ← 改为列表

# agent/core.py - _last_created_alert → _all_created_alerts
@staticmethod
def _all_created_alerts(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract ALL create_alert tool calls from the transcript."""
    alerts: list[dict[str, Any]] = []
    pending_args: dict[str, Any] | None = None
    for msg in messages:
        if msg.get("role") == "assistant":
            for call in msg.get("tool_calls") or []:
                if call["function"]["name"] == "create_alert":
                    # ... 解析参数 ...
                    pending_args = args
        elif msg.get("role") == "tool" and pending_args is not None:
            # ... 合并工具响应 ...
            alerts.append(alert)
            pending_args = None
    return alerts  # ← 返回所有告警

# agent/core.py - _route_after_fetch
def _route_after_fetch(self, state: AgentState) -> str:
    """Pause for confirmation if ANY alert is critical."""
    alerts = state.get("pending_alerts", [])
    if any(a.get("severity") == "critical" for a in alerts):  # ← 检查所有告警
        return "confirm"
    return "notify"

# agent/core.py - _node_confirm
def _node_confirm(self, state: AgentState) -> AgentState:
    alerts = state.get("pending_alerts", [])
    critical = [a for a in alerts if a.get("severity") == "critical"]
    decision = interrupt(critical)  # ← 传递所有 critical 告警
    return {"approval": "approved" if decision else "rejected"}

# agent/core.py - _node_notify
def _node_notify(self, state: AgentState) -> AgentState:
    alerts = state.get("pending_alerts", [])
    if not alerts:
        return {}
    
    if state.get("approval") == "rejected":
        ids = ", ".join(f"#{a.get('alert_id', '?')}" for a in alerts)
        return {"final_answer": f"告警 {ids} 已创建，但被人工拒绝发送通知。"}
    
    for alert in alerts:
        # Skip suppressed alerts that were NOT escalated — already notified.
        if alert.get("suppressed") and not alert.get("escalated"):
            continue
        self._notify(alert)  # ← 逐条发送
    return {}

# main.py - CliApproval
class CliApproval(ApprovalProvider):
    def confirm(self, alerts: list[dict[str, Any]]) -> str:  # ← 接收列表
        print(f"[HITL] {len(alerts)} 条 Critical 告警待确认")
        for i, alert in enumerate(alerts, 1):
            escalated_tag = " [升级]" if alert.get("escalated") else ""
            print(f"  --- 告警 {i} ---")
            print(f"  product: {alert.get('product_id')}{escalated_tag}")
            # ...
```

**为什么有效**：
- 收集所有 `create_alert` 调用，不再丢失
- 路由节点检查所有告警，只要有一条是 critical 就进入 confirm
- 确认界面展示所有 critical 告警，用户一次决策适用于所有
- 通知节点逐条发送，跳过去重且未升级的告警

### 验证方式

```python
# 模拟两条告警的对话历史
alerts = Agent._all_created_alerts([
    # 第一条告警
    {"role": "assistant", "tool_calls": [{"id": "c1", "function": {"name": "create_alert", "arguments": "..."}}]},
    {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"alert_id": 10, ...})},
    # 第二条告警
    {"role": "assistant", "tool_calls": [{"id": "c2", "function": {"name": "create_alert", "arguments": "..."}}]},
    {"role": "tool", "tool_call_id": "c2", "content": json.dumps({"alert_id": 11, ...})},
])
assert len(alerts) == 2
assert alerts[0]["alert_id"] == 10
assert alerts[1]["alert_id"] == 11
```

---

## P1-2：通知发送日志持久化 📊

### 问题描述

**严重级别：P1 - 功能缺陷**

当前通知发送结果没有持久化记录：
- Webhook 发送失败时 fallback 到 `print()`，在 `--schedule` 无终端环境下**告警石沉大海**
- 无法事后审计"哪些告警成功推送了、哪些没推出去"
- 无法统计通知成功率，无法发现"通知系统本身挂了"的问题

**影响场景**：
1. 调度器模式下，Webhook 全部失败
2. Fallback 到 `send_console_alert`，但无终端，print 输出丢失
3. 用户永远不知道这条告警存在
4. 事后排查："为什么没收到告警？" → 无法回答

**根因**：没有 `notification_logs` 表，发送结果只存在于内存中。

### 修复方案

**核心思路**：新增 `notification_logs` 表，记录每次发送尝试的结果。

**代码改动**：

```sql
-- storage/database.py - _SCHEMA
CREATE TABLE IF NOT EXISTS notification_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_id INTEGER,                  -- FK to alerts.id (nullable for console-only)
    product_id TEXT NOT NULL,
    channel TEXT NOT NULL,             -- feishu | dingtalk | console
    success INTEGER NOT NULL,          -- 1 = sent, 0 = failed
    error TEXT,                        -- error message when failed
    message TEXT,                      -- truncated message sent
    sent_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_notification_logs_alert ON notification_logs(alert_id);
CREATE INDEX IF NOT EXISTS idx_notification_logs_sent ON notification_logs(sent_at);
```

```python
# storage/database.py - Database class
def insert_notification_log(
    self, alert_id: int | None, product_id: str, channel: str,
    success: bool, error: str | None = None, message: str | None = None,
) -> None:
    """Record one notification send attempt for audit."""
    self.execute(
        "INSERT INTO notification_logs (alert_id, product_id, channel, success, error, message, sent_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (alert_id, product_id, channel, 1 if success else 0, error, message[:500] if message else None,
         datetime.now().isoformat(timespec="seconds")),
    )

def notification_summary(self, days: int = 7) -> dict[str, Any]:
    """Aggregate notification success rate over the last `days` days."""
    cutoff = _iso_days_ago(days)
    rows = self.execute(
        "SELECT channel, success, COUNT(*) AS n FROM notification_logs "
        "WHERE sent_at >= ? GROUP BY channel, success",
        (cutoff,),
    )
    # ... 聚合统计 ...

# agent/core.py - _notify()
def _notify(self, alert: dict[str, Any]) -> None:
    # ... 构建消息 ...
    result = notifier_tools.send_webhook_alert(message, format="rich")
    
    # Log each channel's result to DB
    db = get_db()
    for r in result.get("results", []):
        db.insert_notification_log(
            alert_id=alert.get("alert_id"),
            product_id=alert.get("product_id", ""),
            channel=r.get("channel", "webhook"),
            success=r.get("sent", False),
            error=r.get("error"),
            message=message[:500],
        )
    
    # Fallback to console if all webhook channels failed
    if not any(r.get("sent") for r in result.get("results", [])):
        notifier_tools.send_console_alert(message)
        db.insert_notification_log(
            alert_id=alert.get("alert_id"),
            product_id=alert.get("product_id", ""),
            channel="console",
            success=True,
            message=message[:500],
        )
```

**为什么有效**：
- 每次发送尝试都记录到数据库，无论成功还是失败
- 可以查询 `notification_logs` 表审计历史
- 可以统计成功率，发现"通知系统本身挂了"的问题
- 即使 Webhook 全部失败，console fallback 也会记录，不会石沉大海

### 验证方式

```python
db.insert_notification_log(alert_id=1, product_id="p1", channel="feishu", success=True, message="test")
db.insert_notification_log(alert_id=1, product_id="p1", channel="dingtalk", success=False, error="timeout")

summary = db.notification_summary(7)
assert summary["total_attempts"] == 2
assert summary["successful"] == 1
assert summary["failed"] == 1
assert summary["success_rate"] == 0.5
```

---

## P2-1：升级告警重新通知 🔄

### 问题描述

**严重级别：P2 - 体验问题**

当告警被去重升级（warning → critical）时，`create_alert` 返回 `suppressed=True`，通知节点看到 `suppressed` 就跳过发送。**升级后的告警没有重新通知**，用户不知道异常已经从 warning 升级为 critical。

### 修复方案

> **后续演进（2026-11-09 / P1-5）**：下方是当时的实现（`escalated` 即重推）。现改为 `create_alert_atomic()` 返回 `should_notify`，**升级只通知一次**，重复确认不再重推。本节保留为历史决策记录。

**当时的核心思路**：在 `_node_notify` 中，只跳过 `suppressed=True` 且 `escalated=False` 的告警；`escalated=True` 的告警即使被去重也要重新通知。

```python
# agent/core.py - _node_notify()
for alert in alerts:
    # Skip suppressed alerts that were NOT escalated — already notified.
    if alert.get("suppressed") and not alert.get("escalated"):
        continue
    self._notify(alert)  # ← 升级的告警会走到这里
```

**为什么有效**：
- `suppressed=True, escalated=False`：纯去重，已通知过，跳过
- `suppressed=True, escalated=True`：升级了，需要重新通知
- `suppressed=False`：新告警，正常通知

---

## P2-2：通知消息内容富化 🎨

### 问题描述

**严重级别：P2 - 体验问题**

当前通知消息是一行裸文本：`[告警] product_id severity=xxx detail`，缺少关键信息：
- alert_id（无法追溯）
- 时间戳（不知道何时发生）
- 升级标记（不知道这是升级告警）
- 结构化格式（难以阅读）

### 修复方案

**核心思路**：构建结构化消息，包含所有关键信息，并使用 `format="rich"` 发送。

```python
# agent/core.py - _notify()
def _notify(self, alert: dict[str, Any]) -> None:
    from datetime import datetime
    
    parts = [
        "🚨 竞品监控告警",
        f"产品: {alert.get('product_id', '未知')}",
        f"级别: {alert.get('severity', '未知')}",
        f"详情: {alert.get('detail', '')}",
        f"告警ID: #{alert.get('alert_id', '?')}",
    ]
    if alert.get("escalated"):
        parts.append("⚠️ [升级] 同类告警重复出现，已自动升级")
    if alert.get("suppressed"):
        parts.append("📋 此告警在去重窗口内已有记录")
    parts.append(f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    message = "\n".join(parts)
    
    result = notifier_tools.send_webhook_alert(message, format="rich")  # ← 使用富文本
    # ...
```

**效果对比**：

**修复前**：
```
[告警] github:facebook/react severity=critical 版本回退
```

**修复后**：
```
🚨 竞品监控告警
产品: github:facebook/react
级别: critical
详情: 版本从 v19.0.0 回退到 v18.3.1
告警ID: #42
⚠️ [升级] 同类告警重复出现，已自动升级
时间: 2026-03-09 14:30:00
```

---

## P3-3：签名每次重试重新生成 🔐

### 问题描述

**严重级别：P3 - 潜在风险**

当前签名生成在重试循环之外：
```python
timestamp = str(int(time.time()))
url = f"{url}?timestamp={timestamp}&sign={quote(_feishu_sign(timestamp), safe='')}"
resp = _post(url, payload)  # _post 有重试机制
```

如果 `_post` 重试（指数退避最大 10 秒），签名中的 timestamp 可能已过期。飞书/钉钉服务端通常有 ±60 秒容忍窗口，目前没问题，但如果未来收紧到 ±5 秒就会失败。

### 修复方案

**核心思路**：将签名生成移入重试循环内部，每次重试都重新生成签名。

```python
# tools/notifier.py
@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=10), ...)
def _signed_post_feishu(base_url: str, payload: dict[str, Any]) -> dict[str, Any]:
    """POST to Feishu with fresh signature on each retry attempt."""
    timestamp = str(int(time.time()))  # ← 每次重试都重新生成
    url = f"{base_url}?timestamp={timestamp}&sign={quote(_feishu_sign(timestamp), safe='')}"
    resp = requests.post(url, json=payload, timeout=15)
    resp.raise_for_status()
    return resp.json()

@retry(...)
def _signed_post_dingtalk(base_url: str, payload: dict[str, Any]) -> dict[str, Any]:
    """POST to DingTalk with fresh signature on each retry attempt."""
    timestamp = str(round(time.time() * 1000))
    url = f"{base_url}&timestamp={timestamp}&sign={quote(_dingtalk_sign(timestamp), safe='')}"
    # ...
```

**为什么有效**：
- 每次重试都生成新的 timestamp 和签名
- 即使重试延迟 10 秒，签名仍然是最新的
- 防止未来服务端收紧时间窗口导致的失败

---

## 测试覆盖

所有改动都有对应的测试用例：

```python
# tests/test_agent_hitl.py
- test_critical_pauses: 验证 critical 告警暂停等待确认
- test_critical_approve_sends: 验证批准后发送
- test_critical_reject_records: 验证拒绝后记录
- test_warning_does_not_pause: 验证 warning 不暂停
- test_no_alert_routes_through: 验证无告警直接通过
- test_pending_alerts_carry_real_alert_ids: 验证告警 ID 正确合并
- test_multiple_alerts_collected: 验证多条告警全部收集
- test_escalated_severity_synced: 验证升级后 severity 同步

# tests/test_notifier.py
- test_sign_is_url_encoded_in_url: 验证签名 URL 编码
- test_feishu_rich_uses_post_type: 验证飞书富文本格式
- test_dingtalk_rich_uses_markdown: 验证钉钉 markdown 格式

# tests/_verify_changes.py（验证脚本）
- Test 1-5: 验证核心逻辑（告警收集、升级同步、工具列表）
- Test 6-7: 验证数据库和告警升级
```

---

## 影响范围

### 改动的文件

- `agent/core.py`：AgentState、_build_tools、_TOOL_FUNCTIONS、_all_created_alerts、_route_after_fetch、_node_confirm、_node_notify、_notify、run、resume
- `tools/alert.py`：create_alert（新增 current_severity 返回）
- `storage/database.py`：新增 notification_logs 表、insert_notification_log、notification_summary
- `main.py`：CliApproval（接收告警列表）
- `tools/notifier.py`：_signed_post_feishu、_signed_post_dingtalk（新增）
- `tests/test_agent_hitl.py`：更新测试用例
- `tests/test_notifier.py`：更新测试用例

### 向后兼容性

- **Breaking Change**：`Agent.run()` 返回值从 `(str, dict | None)` 改为 `(str, list[dict])`
- **Breaking Change**：`ApprovalProvider.confirm()` 参数从 `dict` 改为 `list[dict]`
- 现有调用代码需要适配新的返回类型

### 数据库迁移

无需手动迁移。新增的 `notification_logs` 表会在下次启动时自动创建（`CREATE TABLE IF NOT EXISTS`）。

---

## 总结

本次升级解决了通知系统的 7 个问题：

| 优先级 | 问题 | 修复方案 |
|--------|------|----------|
| **P0** | LLM 绕过 HITL 门控 | 从 tools 列表移除通知工具 |
| **P0** | 升级后 severity 未同步 | create_alert 返回 current_severity |
| **P1** | 多条告警被吞掉 | pending_alert 改为 pending_alerts 列表 |
| **P1** | 通知发送无日志 | 新增 notification_logs 表 |
| **P2** | 升级告警未重新通知 | 只跳过去重且未升级的告警 |
| **P2** | 通知消息内容简陋 | 结构化消息 + 富文本格式 |
| **P3** | 签名重试可能过期 | 签名生成移入重试循环 |

**核心原则**：
1. **架构约束优于提示词约束**：LLM 看不到的工具才是真正安全的
2. **数据完整性**：升级后的状态必须同步到所有下游组件
3. **可观测性**：所有发送尝试都记录，不留盲区
4. **最小权限**：只给 LLM 它需要的工具，不给多余的
