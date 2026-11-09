# 项目工作流程详解

本文档描述 competitor-monitor 从触发到结论的完整工作流——涵盖三种启动方式、Agent 内部图执行、LLM ReAct 循环、工具调用明细、HITL 门控、通知/报告/评估落库，以及测试与 CI。

当前项目状态、运行方式、验证基线和已知限制见
[project-overview.md](project-overview.md)。

---

## 0. 总览：一次巡检的完整旅程

```
触发 (手动 / 任务 / 定时)
  │
  ▼
main.py 解析参数 ──► 构造 Agent ──► graph.invoke()
  │
  ▼
┌──────────── langgraph 图 (agent/core.py) ────────────┐
│                                                       │
│  fetch_analyze ─► explain ─► 路由 ─► confirm (仅 critical) │
│   (LLM ReAct 循环)      │            │                    │
│   ⚠️ LLM 看不到         │            ▼ approve          │
│    通知工具              └───►  notify ◄──┐ reject       │
│                                 │       │             │
│                                 ▼       │             │
│                              report ◄───┘             │
└───────────────────────────────────────────────────────┘
  │
  ▼
评估记录 (eval_runs) + 落库 (raw_data/baselines/alerts/notification_logs) + 产物 (报告文件)
```

**核心原则贯穿全程**：LLM 只决策，代码只计算，通知由流水线节点发出。

---

## 1. 触发阶段

### 1.1 三种启动方式（main.py）

| 命令 | 触发类型 | 流程 |
| --- | --- | --- |
| `python main.py --repo "facebook/react" --check` | 手动巡检 | 构造任务消息 → 跑完整图 |
| `python main.py --task "..."` | 自由任务 | 原样作为用户消息 → 跑完整图 |
| `python main.py --schedule` | 定时巡检 | 遍历**产品注册表**（active 产品）→ 每产品注册 APScheduler 任务（默认每日 cron，可配置分钟间隔）→ 按点触发 |

### 1.2 参数解析（main.py `parse_args`）

```
--repo REPO                仓库名，构造标准巡检消息
--task TASK                自由任务文本（覆盖 --repo）
--check                    手动触发一次
--register ID SRC METRIC   注册产品到监控注册表（--product-args 传采集参数 JSON）
--unregister ID            暂停监控某产品（保留历史）
--list-products            列出注册产品（含 paused）
--schedule                 定时模式（无参，遍历注册表 active 产品）
--schedule-now             启动时立即先跑一轮
--interval-minutes N       改为每 N 分钟巡检（60=1小时，1440=1天；默认读 .env）
--start-now                interval 锚点取启动分钟（默认按 SCHEDULE_HOUR:MINUTE）
--start-at HH:MM           覆盖固定时间锚点（每日 cron 或 interval 通用）
--approval-timeout N       HITL 确认超时（秒，0=无限等，默认 120）
```

### 1.3 产品注册表（tools/registry.py + monitored_products 表）

调度器的数据来源。注册表解耦"监控什么"（DB）与"怎么跑"（agent）：

```
--register "github:facebook/react" github latest_version \
    --product-args '{"owner": "facebook", "repo": "react"}'
    └─► 校验 source 合法（create_collector 探活）→ upsert monitored_products
        （product_id 主键，重复注册 = 更新配置 + active=1）

--unregister "github:facebook/react"
    └─► active=0（保留行与历史数据，可从 --list-products 看到 [paused]）
```

### 1.4 定时调度（scheduler/job.py）

```
BlockingScheduler (主进程阻塞)
  ├─ register_jobs: 遍历 get_db().list_products(active_only=True)
  │    └─ 无 active 产品 → ValueError 提示先 --register
  │    └─ 每产品一个 APScheduler 任务：
  │         SCHEDULE_INTERVAL_MINUTES=0 → CronTrigger(SCHEDULE_HOUR:SCHEDULE_MINUTE)
  │         SCHEDULE_INTERVAL_MINUTES=N → IntervalTrigger(minutes=N)，起点按分钟对齐
  │         job id: "daily-check-{product_id 转义}"
  └─ run_daily_check(product):
        Agent()  ← 默认 auto-approve（定时任务不等人类）
        任务消息按注册表字段构造：
        "对注册产品 {id} 执行例行巡检：用 {source} 源采集 {metric} 指标，
         与 30 天基线对比，异常则告警。采集参数: {args}"
        异常只记日志，不炸调度器循环
```

**要点**：定时任务用 `_AutoApprove` provider——critical 告警也直接放行，保证无人值守时巡检不被卡死。

### 1.5 Web 管理台数据流（webapp/app.py）

Web 管理台有两条相互独立的执行链路：

```
Agent 巡检：
  Web UI 手动/调度
    -> TaskRunner（每次新建独立 Agent 实例）
    -> langgraph / LLM / HITL
    -> 告警、通知、报告

App Store 实时评分：
  appstore_apps(active=1)
    -> AppStoreLiveScheduler（每应用 IntervalTrigger 30s，独立 BackgroundScheduler）
    -> AppStoreCollector -> iTunes Search API
    -> appstore_rating_samples（30 秒原始样本，保留 24h）
    -> appstore_rating_rollups（5 分钟聚合桶，保留 30d）
    -> GET /api/appstore/overview?window=1h|6h|24h|7d
    -> 确定性降采样（每应用每窗口 <= 300 点）
    -> /appstore 前端每 10 秒轮询 -> 每应用独立 ECharts 卡片
```

App Store 清理任务每 5 分钟删除超过 24 小时的原始样本和超过 30 天的聚合桶；添加、移除或重新激活应用后会重建对应任务。实时评分链路不经过 `TaskRunner`、langgraph、prompt 或 Function Calling。

`create_app(scheduler_enabled=False)` 用于测试：lifespan 不启动通用 Web 调度器和 App Store 实时调度器，`app.state.appstore_scheduler` 保持 `None`，因此测试不会产生后台采集任务或 iTunes 网络请求。

---

## 2. Agent 初始化（agent/core.py `Agent.__init__`）

```
校验 OPENAI_API_KEY ──缺失则 AgentError，main.py 捕获后 exit 1
  │
  ▼
创建 OpenAI client (base_url 支持 DeepSeek 等兼容端点)
  │
  ▼
_build_tools() ──► 合并 7 个 tools 模块的 TOOL_SPECS ──► 19 个 LLM 可见工具
  │                （collector/product_web/baseline/alert/report/eval/registry）
  │                ⚠️ notifier_tools 故意排除 —— LLM 看不到通知工具
  ▼
graph = None ← 惰性编译（首次 run 时才 _build_graph，绑定当前 DB 连接）
```

**关键设计**：
1. graph 惰性编译。`_build_graph()` 里的 `_checkpointer()` 会新建独立 SQLite 连接（`check_same_thread=False` + WAL），这是 langgraph 节点跑 worker 线程的并发要求。
2. **最小权限**：通知工具（`send_console_alert` / `send_webhook_alert`）不在 `_build_tools()` 中，也不在 `_TOOL_FUNCTIONS` 分发表中。LLM **根本不知道它们存在**，所以不可能绕过 HITL 门控自行发通知。通知由 `_notify()` 节点直接调用 Python 函数完成。

---

## 3. 图执行阶段（agent/core.py）

### 3.1 节点与边

```
START ──► fetch_analyze ──► explain ──► [路由] ──► confirm ──► notify ──► report ──► END
                                                   │         │
                                                   └────────► notify ◄────────┘
                                               (warning/info/无告警)
```

### 3.2 节点职责明细

| 节点 | 函数 | 职责 | 产出 |
| --- | --- | --- | --- |
| `fetch_analyze` | `_node_fetch_analyze` | 驱动 LLM ReAct 循环（见 §4） | `messages` 完整对话、`final_answer`、`pending_alerts`（从 transcript 提取**所有** create_alert 调用） |
| `explain` | `_node_explain` | 为会推送的告警生成 facts + inference；best-effort，不参与判定 | 更新 `pending_alerts[*].explanation`，写 `alert_explanations` |
| 路由 | `_route_after_fetch` | **确定性判断**：`pending_alerts` 中**任意一条** `severity == "critical"` ? confirm : notify | 分支选择 |
| `confirm` | `_node_confirm` | `interrupt(critical_alerts)` 暂停图，等人类决策（展示所有 critical 告警） | resume 后写 `approval: approved/rejected` |
| `notify` | `_node_notify` | 遍历 pending_alerts，按 approval 发通知或记录拒绝；跳过已去重且未升级的告警 | 无状态产出 |
| `report` | `_node_report` | 透传 final_answer | — |

### 3.3 路由判定（纯代码，不靠 LLM）

`_route_after_fetch` 检查 `pending_alerts` **列表**中是否有任何 critical 告警：

```python
alerts = state.get("pending_alerts", [])
if any(a.get("severity") == "critical" for a in alerts):
    return "confirm"   # 走 HITL
return "notify"        # warning/info/无告警直通
```

**要点**：
- severity 来自两条路径：LLM 在 `create_alert` 参数里给的（原始值），以及 DB 升级后 `_all_created_alerts` 同步的 `current_severity`。路由看到的是**最终真实级别**
- "该不该暂停"是代码定的——LLM 无法绕开门控（通知工具也不在 tools 列表里）
- 多条告警只要有一条是 critical 就走 confirm

### 3.4 HITL 暂停与恢复

```
run() 第一次 invoke
  └─► fetch_analyze 完成 ──► 路由发现 critical ──► confirm 节点 interrupt(critical_alerts)
        └─► langgraph 抛 __interrupt__，invoke 返回
run() 检查 checkpoint.next（非空 = 确实暂停）
  └─► 返回 (final_answer, pending_alerts)  ← main.py 拿到列表就知道要问人

main.py: CliApproval().confirm(pending_alerts)  →  打印所有 critical 告警列表，读 stdin
  └─► agent.resume(decision == "approved")
        └─► graph.invoke(Command(resume=decision))
              └─► interrupt() 的返回值 = decision
              └─► confirm 节点写 approval → notify 节点执行
```

**恢复线程隔离**：thread_id = `"monitor-run-" + md5(任务消息)[:12]`——同任务恢复同 checkpoint，不同任务互不干扰。

### 3.5 超时机制（main.py CliApproval）

```
Timer(args.approval_timeout, 自动拒绝) 启动
  └─► 超时未输入 → 自动追加 "rejected" 并打印提示
input() 读到输入 → timer.cancel()
答案 ∈ {approve, y, yes} → approved，否则 rejected
```

CLI 确认界面展示所有 critical 告警：
```
============================================================
[HITL] 2 条 Critical 告警待确认
  --- 告警 1 ---
  product: github:facebook/react [升级]
  detail : 版本从 v19.0.0 回退到 v18.3.1
  alert  : #42
  --- 告警 2 ---
  product: ecommerce:P1001
  detail : 价格暴跌 38.42%
  alert  : #43
============================================================
```

---

## 4. LLM ReAct 循环（fetch_analyze 节点内部）

### 4.1 循环结构

```
messages = [system(prompts.py), user(任务消息)]
  │
  ▼
for _ in range(MAX_STEPS=15):          # 硬上限，防失控烧钱
  │
  ├─► OpenAI chat.completions.create(model, messages, tools=15个工具定义)
  │
  ├─► 有 tool_calls ?
  │     ├─ YES: messages += [assistant消息, 每个调用的tool结果]
  │     │        tool 结果 = _dispatch(call) 的 JSON 字符串
  │     │        （见 §5 工具调用机制）
  │     └─ NO:  循环结束，message.content 即最终报告
  │
  ▼
返回 {messages, final_answer, pending_alerts(提取所有)}
```

### 4.2 System Prompt 约束（agent/prompts.py）

LLM 被明确告知：
1. 只做编排，不计算数学（用 compare_metrics）
2. 每次检查：先采集 → 再基线 → 再比较
3. 异常时调 create_alert（severity 规范：info/warning/critical）
4. **工作止于 create_alert**——通知由流水线节点在运行后送达，LLM 无通知工具可用
5. 结束前调 generate_report
6. 工具出错就优雅结束，不瞎重试不编数据
7. 不向用户要确认，自主跑完

**要点**：主防线是通知工具根本不在 tools 列表里（LLM 看不到），这是**架构硬约束**，不依赖 prompt。prompt 只陈述职责边界，不再点名 LLM 根本看不到的工具名，也不承担拦截职责。若有人误把通知工具加回列表，回归测试 `tests/test_agent_hitl.py::test_notifier_tools_invisible_to_llm` 会直接变红。

---

## 5. 工具调用机制（_dispatch）

### 5.1 调用链路

```
LLM 输出 tool_calls → _dispatch(call)
  ├─ 解析 function.arguments JSON
  │    ├─ JSON 坏 → 返回 {"error": "Invalid tool arguments JSON: ..."}
  │    └─ OK
  ├─ _TOOL_FUNCTIONS.get(name)
  │    ├─ 无 → 返回 {"error": "Unknown tool: ..."}
  │    └─ 有 → func(**args)
  │         ├─ 成功 → json.dumps(结果, ensure_ascii=False, default=str)
  │         └─ 异常 → {"error": "类型: 信息"}  ← 不抛死循环，报告给 LLM 让它决定
  └─ 结果作为 role=tool 消息回填 messages
```

### 5.2 工具清单（19 个 LLM 可见 + 2 个仅内部）

#### LLM 可见工具（19 个，注册在 `_build_tools()` + `_TOOL_FUNCTIONS`）

| 工具 | 模块 | 参数 | 返回要点 | 副作用 |
| --- | --- | --- | --- | --- |
| `collect_latest_release` | collector | owner, repo, store=true | product_id/metric/value/extras(release_time, release_notes, html_url) | store 时写 raw_data |
| `collect_product_price` | collector | sku, source=demo/http, base_url, store | value=价格 float | 写 raw_data；http 缺 base_url 报错 |
| `collect_feed_price` | product_web | sku, feed_url, format=auto/csv/json/xml, store=true | value=价格 float | 写 raw_data |
| `collect_jsonld_price` | product_web | url, sku?, store=true | value=价格 float | 写 raw_data |
| `discover_sitemap_urls` | product_web | sitemap_url, url_contains?, limit=100 | urls[url/lastmod]/count/truncated | 无，只发现 URL |
| `collect_appstore_rating` | collector | app_id, country | value=评分 0-5，extras(rating_count, app_name, icon_url) | 写 raw_data |
| `get_baseline` | baseline | product_id, metric, days | baseline_value(均值)/data_points/values | 均值缓存进 baselines 表 |
| `compare_metrics` | baseline | current, baseline, threshold=0.1, allow_upward | is_anomaly/direction/deviation_ratio/reason | 无（纯计算） |
| `compare_version_change` | baseline | product_id, metric, days, current | change=upgrade/downgrade/same/first/unknown + previous/reason | 无（确定性版本比较，排除刚采集的当前值后与上一次观测比） |
| `get_statistics` | baseline | product_id, metric, days | mean/median/stddev/min/max | 无 |
| `detect_outliers` | baseline | product_id, metric, days, current, contamination=0.05 | fitted(需10+点)/history_outliers/current_is_outlier | 无（sklearn Isolation Forest） |
| `predict_trend` | baseline | product_id, metric, days, horizon=7 | fitted(需3+点)/direction/slope_per_day/predicted_value/change_ratio | 无（线性回归） |
| `create_alert` | alert | product_id, severity, detail, alert_type=anomaly | alert_id/created/suppressed/**escalated**/**current_severity** | 写 alerts 表（24h 去重 + 重复自动升级） |
| `check_duplicate_alert` | alert | product_id, alert_type, hours | is_duplicate/existing_alert_id | 无 |
| `generate_report` | report | summary, checks, alerts, findings, scope, format=md/html | report_path/chars/template/format | 写 data/reports/report-时间戳.(md\|html) |
| `eval_summary` | eval | days=7 | total/success/success_rate/avg_latency | 无 |
| `register_product` | registry | product_id, source, metric, args | registered/source/metric/args | 写 monitored_products（source 校验） |
| `list_products` | registry | active_only=true | products[product_id/source/args/metric/active] | 无 |
| `unregister_product` | registry | product_id | deactivated/product_id | monitored_products active=0 |

#### 仅内部工具（2 个，不在 `_build_tools()` 和 `_TOOL_FUNCTIONS` 中）

| 工具 | 模块 | 调用方式 | 说明 |
| --- | --- | --- | --- |
| `send_console_alert` | notifier | `_notify()` 直接调用 Python 函数 | Webhook 全失败时的 fallback |
| `send_webhook_alert` | notifier | `_notify()` 直接调用 Python 函数 | 飞书/钉钉推送，HMAC 加签 |

**安全设计**：这两个工具不注册到 LLM 的 tools 列表。LLM 看不到它们，所以不可能绕过 HITL 门控自行发通知。

### 5.3 网络请求约定（所有 HTTP 采集器/通知）

```
tenacity: retry_if_exception_type(RequestException)
          stop_after_attempt(3)      ← 最多 3 次
          wait_exponential(1, max=10) ← 指数退避 1s→2s→4s
```

---

## 6. 通知阶段（notify 节点）

### 6.1 通知流程

```
_node_notify(state):
  ├─ pending_alerts 为空 → 直接返回（无告警巡检）
  ├─ approval == "rejected" → final_answer 记"被拒绝发送"，不发任何推送
  └─ 其他（approved 或 warning/info 直通）→ 遍历每条告警：
        ├─ suppressed=True AND escalated=False → 跳过（纯去重，已通知过）
        └─ 其他（新告警 / 升级告警）→ _notify(alert):
              构建结构化富文本消息（见 §6.2）
              send_webhook_alert(message, format="rich")   ← 默认通道
                └─ 每通道结果写 notification_logs 表
                └─ 所有通道都失败 → send_console_alert(message) 兜底
                     └─ console 结果也写 notification_logs 表
```

### 6.2 通知消息格式

```
🚨 竞品监控告警
产品: github:facebook/react
级别: critical
详情: 版本从 v19.0.0 回退到 v18.3.1
告警ID: #42
⚠️ [升级] 同类告警重复出现，已自动升级     ← 仅 escalated=True 时
📋 此告警在去重窗口内已有记录              ← 仅 suppressed=True 时
时间: 2026-03-09 14:30:00
```

通过 `format="rich"` 发送：
- **飞书**：`post` 卡片（每行一个段落，标题"竞品监控告警"）
- **钉钉**：markdown 类型

### 6.3 飞书/钉钉通道细节

- 飞书：`?timestamp={秒}&sign=base64(hmac(key=timestamp\nsecret, msg=''))`
- 钉钉：`&timestamp={毫秒}&sign=base64(hmac(key=secret, msg=timestamp\nsecret))`
- **sign 必须 URL 编码**（`quote(sign, safe='')`）——base64 含 `+` `/` `=`，不编码会被 URL 解码篡改 → 飞书 19021
- **签名在每次重试时重新生成**：`_signed_post_feishu` / `_signed_post_dingtalk` 在 tenacity 重试循环内生成 timestamp + sign，防止指数退避导致签名过期
- 未配置 URL 的通道返回 `skipped`，不报错

### 6.4 通知审计（notification_logs 表）

每次发送尝试（无论成功/失败）都记录：

| 字段 | 说明 |
| --- | --- |
| `alert_id` | 关联的告警 ID（nullable） |
| `product_id` | 产品标识 |
| `channel` | feishu / dingtalk / console |
| `success` | 1=发送成功，0=失败 |
| `error` | 失败原因 |
| `message` | 发送的消息（默认截断 2000 字） |
| `sent_at` | 发送时间 |

可通过 `notification_summary(days)` 查询聚合统计：
```python
{
    "window_days": 7,
    "total_attempts": 15,
    "successful": 13,
    "failed": 2,
    "success_rate": 0.8667,
    "by_channel": {
        "feishu": {"sent": 10, "failed": 1},
        "dingtalk": {"sent": 3, "failed": 1}
    }
}
```

---

## 6.5 告警升级（create_alert 内）

同 product+type 在去重窗口（24h）内**重复出现**时，不静默抑制：

```
重复告警触发时：
  ├─ 原 severity == warning → 升级为 critical + detail 追加 "[升级: 同类告警重复出现]"
  │                            → 返回 current_severity: "critical"
  ├─ 原 severity == critical → 保持 critical + detail 追加 "[重复确认]"
  │                            → 返回 current_severity: "critical"
  └─ 原 severity == info     → 不变
                               → 返回 current_severity: "info"
返回 escalated: true/false + current_severity: 实际级别
```

语义：一次大跌可能是噪音，**同类型反复出现是真实问题的信号**——升级确保重复异常被提升到 HITL 门控。

**severity 同步链路**：
```
create_alert 返回 current_severity: "critical"
  → _all_created_alerts 检测到 escalated=True，用 current_severity 覆盖 LLM 传入的 severity
    → pending_alerts 里的 severity 变为 "critical"（即使 LLM 传的是 "warning"）
      → _route_after_fetch 看到 critical → 走 confirm 节点
```

**升级告警只通知一次（P1-5）**：`create_alert` 改走 `Database.create_alert_atomic()` 单事务，`_node_notify` 跳过 `suppressed=True AND should_notify=False` 的告警。warning→critical 的**首次**升级返回 `should_notify=True`（让团队知道级别提升），之后的重复确认（含 critical 重复）返回 `False`，避免去重窗口内每轮重复推送；旧 transcript 形状回退到 `escalated` 兼容。

---

## 7. 报告阶段（fetch_analyze 内 LLM 调用 generate_report）

LLM 在循环末尾自行调用 `generate_report(summary, checks, alerts, findings, scope, format)`：

```
templates/report.md.j2   格式=md    → data/reports/report-YYYYMMDD-HHMMSS.md
templates/report.html.j2 格式=html  → data/reports/report-YYYYMMDD-HHMMSS.html
  ├─ 执行摘要
  ├─ 检查明细表 (product/metric/current/baseline/deviation/status)
  ├─ 告警记录（severity 徽章）
  └─ 详细发现
        ▼
data/reports/  ← 每次巡检一份
```

HTML 模板带完整样式（渐变头部、状态色、徽章），可直接浏览器打开分享；飞书富文本推送配 `send_webhook_alert(format="rich")` 组成"HTML 落盘 + 富文本摘要推送"组合。模板可改不动代码；无数据时渲染空态文案。

---

## 8. 评估阶段（Agent.run/resume 外围）

```
run() 完成（未暂停）:
  latency = 计时
  _record_eval(task, success=True, latency) ──► 写 eval_runs

run() 异常抛出:
  _record_eval(success=False, error=str(e))  ──► 写 eval_runs，然后 re-raise

resume() 完成:
  _record_eval(success=True, latency)
```

**成功定义（客观）**：图跑完无异常 = 成功。HITL 暂停**不算**失败（resume 后才记一次）。LLM 不自评。

`eval_summary(days)` 聚合：success_rate = 成功数/总数，avg/max 延迟。

---

## 9. 数据落库明细（storage/database.py）

```
Database 单例（tools/helpers.get_db()，线程锁保护）
  │
  ├─ raw_data    每次采集 1 行：product_id, metric, value(JSON), collected_at
  ├─ baselines   均值缓存：(product_id, metric, window_days) 主键 upsert
  ├─ alerts      告警 1 行：product_id, alert_type, severity, detail, created_at
  │              去重查询：同 product+type 且 created_at ≥ now-24h → 抑制 + 升级
  │              升级时 severity 原地更新 + 返回 current_severity
  ├─ eval_runs   每次运行 1 行：task, success, error, tool_calls, latency_ms,
  │              product_id, collection_ok, error_summary
  ├─ monitored_products  注册表：product_id, source, args(JSON), metric, active
  ├─ notification_logs   通知审计：alert_id, product_id, channel, success, error, message, sent_at
  ├─ scheduler_settings  Web 调度设置：interval_minutes, start_now, start_at, updated_at
  ├─ alert_explanations  告警解释：facts, inference, sources, search_query, model, created_at
  ├─ appstore_apps       App Store 实时清单和最近采集状态
  ├─ appstore_rating_samples  30 秒原始评分样本，保留 24h
  └─ appstore_rating_rollups  5 分钟聚合桶，保留 30d
```

所有写操作经 `threading.Lock` 串行化；checkpoint 走**独立连接**（WAL 模式）避免与工具读写抢锁。

---

## 10. 测试与 CI 流程

### 10.1 本地测试

```
python -m pytest              # 346 项本地测试通过，另 8 项网络测试默认跳过
python -m pytest -m network   # 真实 API / Feed / Sitemap / JSON-LD
```

测试分层：
| 文件 | 测什么 |
| --- | --- |
| test_database.py | 建表/CRUD/窗口过滤/upsert/去重过期/eval 聚合 |
| test_baseline.py | compare_metrics 8 边界/均值/统计/IF 拟合与分类/趋势预测 |
| test_collectors.py | 工厂注册/demo 确定性（含跨进程）/错误路径/落库 |
| test_notifier.py | 飞书钉钉签名向量/无 URL 跳过/未知通道/rich payload/URL 编码 |
| test_alert.py | 创建/去重/不同 type+product 不误杀/重复升级 |
| test_registry.py | 注册/无效源拒绝/upsert/停用保留 |
| test_report.py | 渲染全 section/空态/文件名/HTML 格式 |
| test_agent_hitl.py | 真实 langgraph + 脚本化 fake LLM：critical 暂停/approve/reject/warning 直通/无告警/alert_id 合并/多条告警收集/升级 severity 同步 |
| test_eval.py | record+聚合 |
| test_appstore_live.py | App Store 清单/样本/聚合/窗口降采样/清理/实时调度器 |
| test_webapp.py | Web 页面/API/HITL/调度器/App Store 页面与后台采集隔离 |
| test_product_web_live.py | 公开 CSV/JSON/XML Feed、Allbirds Sitemap、ProductGroup JSON-LD（仅 network） |

**隔离机制**：`tmp_db` fixture 把 `config.DB_PATH` 指向 tmp_path 并重置 `get_db()` 单例——测试写临时库，不碰真实 `data/monitor.db`。

### 10.2 CI（.github/workflows/ci.yml）

```
push/PR → ubuntu-latest × [Python 3.10, 3.12]
  ├─ checkout → setup-python → pip install -r requirements.txt pytest
  └─ python -m pytest -m "not network"   ← 网络测试在 CI 不跑
```

---

## 11. 故障排查速查

| 症状 | 原因 | 处理 |
| --- | --- | --- |
| `CERTIFICATE_VERIFY_FAILED` | Steam++ 加速器劫持 TLS（Windows） | 退出 Steam++（查 `Steam++.Accelerator` 进程）；禁 verify=False |
| 飞书 `19021 sign match fail` | **sign 未 URL 编码**（base64 含 +/=） | 已修：`quote(sign, safe='')`；勿误判为限流 |
| 飞书签名过期（重试后 19021） | 签名在重试外生成，退避后 timestamp 过期 | 已修：`_signed_post_feishu` 在重试循环内生成签名 |
| 钉钉 `310000` | 时间戳单位错（秒 vs 毫秒） | 已修：URL 与签名共用毫秒 |
| `Unknown tool: xxx` | 新增工具漏注册 `_TOOL_FUNCTIONS` | 检查注册规则（TOOL_SPECS/分发表/prompt）；通知工具**故意不注册** |
| LLM 自行调用 send_webhook_alert | 通知工具误注册到 `_build_tools()` | 立即从 `_build_tools()` 和 `_TOOL_FUNCTIONS` 移除 notifier_tools |
| `sqlite3.OperationalError: not an error` | 连接共享/跨线程 | 已修：SqliteSaver 独立连接 + WAL |
| `Agent exceeded max steps` | ReAct 超过 15 轮 | 提高 MAX_STEPS 或精简任务 |
| 控制台中文乱码 | Windows GBK 显示 | 日志文件 UTF-8 正常，非 bug |
| GitHub 403 频发 | 匿名限流 60 次/h | `.env` 配 GITHUB_TOKEN |
| demo 价格跨进程不同 | `hash()` 进程随机种子 | 已修：hashlib.md5 稳定哈希 |
| 升级告警未走 HITL | severity 未同步到路由 | 已修：`_all_created_alerts` 用 `current_severity` 覆盖 |
| 多条告警只通知最后一条 | `_last_created_alert` 只取最后一条 | 已修：`_all_created_alerts` 收集所有 |
| Webhook 全失败后告警丢失 | 调度器无终端，console fallback 的 print 丢失 | 已修：notification_logs 表记录每次发送 |

---

## 12. 一次完整巡检的时序（真实样例）

```
$ python main.py --task "检查 SKU P1001 的价格，异常则告警" --check
│
│ [fetch_analyze 节点 — LLM 自主决定]
│
├─ LLM: Thought→ 先采集价格
│   Action: collect_product_price(sku=P1001, source=demo)
│   Observation: {"product_id": "ecommerce:P1001", "value": 55.83, ...}
│        └─ 写入 raw_data
│
├─ LLM: Thought→ 查 30 天基线
│   Action: get_baseline(ecommerce:P1001, price, 30)
│   Observation: {"baseline_value": 90.66, "data_points": 6, ...}
│
├─ LLM: Thought→ 数值比较交给代码
│   Action: compare_metrics(55.83, 90.66)
│   Observation: {"is_anomaly": true, "deviation_ratio": 0.3842, ...}
│
├─ LLM: Thought→ 确认异常，创建 critical 告警
│   Action: create_alert(ecommerce:P1001, critical, "下跌38.42%", price_drop)
│   Observation: {"alert_id": 5, "created": true, "suppressed": false, "escalated": false}
│
├─ LLM: Thought→ 生成报告
│   Action: generate_report(summary=..., checks=[...], alerts=[...])
│   Observation: {"report_path": "data/reports/report-....md"}
│
├─ LLM: 结束 → content = 【检查报告】...
│
│ [_all_created_alerts 提取] pending_alerts = [{alert_id: 5, severity: "critical", ...}]
│
│ [路由] any(severity == "critical") → confirm 节点
│
├─ interrupt(critical_alerts) ──► run() 返回 pending_alerts
│
│ [main.py CLI 确认]
│
├─ ============================================================
│  [HITL] 1 条 Critical 告警待确认
│    --- 告警 1 ---
│    product: ecommerce:P1001
│    detail : SKU P1001 当前价格 55.83，30 天基线 90.66，下跌 38.42%
│    alert  : #5
│  ============================================================
│  输入: approve
│
│ [resume(True)]
│
├─ confirm 节点: approval=approved
├─ notify 节点: 遍历 pending_alerts
│   └─ _notify(alert):
│        构建富文本消息:
│        🚨 竞品监控告警
│        产品: ecommerce:P1001
│        级别: critical
│        详情: SKU P1001 当前价格 55.83，30 天基线 90.66，下跌 38.42%
│        告警ID: #5
│        时间: 2026-03-09 14:30:00
│        └─ send_webhook_alert(message, format="rich") → 飞书/钉钉群收到推送
│        └─ 写 notification_logs: channel=feishu, success=1
│        └─ 写 notification_logs: channel=dingtalk, success=1
│      └─ eval_runs 记 1 条成功
└─ 输出最终报告
```

---

*文档版本：2026-03-09，对应通知系统升级（P0-P3）之后的工作区状态。*
