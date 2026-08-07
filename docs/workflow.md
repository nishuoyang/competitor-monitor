# 项目工作流程详解

本文档描述 competitor-monitor 从触发到结论的完整工作流——涵盖三种启动方式、Agent 内部图执行、LLM ReAct 循环、工具调用明细、HITL 门控、通知/报告/评估落库，以及测试与 CI。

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
│  fetch_analyze ──► 路由判定 ──► confirm (仅 critical)  │
│   (LLM ReAct 循环)   │            │                    │
│                       │            ▼ approve          │
│                       └───►  notify ◄──┐ reject       │
│                                 │       │             │
│                                 ▼       │             │
│                              report ◄───┘             │
└───────────────────────────────────────────────────────┘
  │
  ▼
评估记录 (eval_runs) + 落库 (raw_data/baselines/alerts) + 产物 (报告文件)
```

**核心原则贯穿全程**：LLM 只决策，代码只计算。

---

## 1. 触发阶段

### 1.1 三种启动方式（main.py）

| 命令 | 触发类型 | 流程 |
| --- | --- | --- |
| `python main.py --repo "facebook/react" --check` | 手动巡检 | 构造任务消息 → 跑完整图 |
| `python main.py --task "..."` | 自由任务 | 原样作为用户消息 → 跑完整图 |
| `python main.py --schedule` | 定时巡检 | 遍历**产品注册表**（active 产品）→ 每产品注册 APScheduler cron 任务 → 按点触发 |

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
  │    └─ 每产品一个 cron 任务（SCHEDULE_HOUR:SCHEDULE_MINUTE，默认 09:00）
  │         job id: "daily-check-{product_id 转义}"
  └─ run_daily_check(product):
        Agent()  ← 默认 auto-approve（定时任务不等人类）
        任务消息按注册表字段构造：
        "对注册产品 {id} 执行例行巡检：用 {source} 源采集 {metric} 指标，
         与 30 天基线对比，异常则告警。采集参数: {args}"
        异常只记日志，不炸调度器循环
```

**要点**：定时任务用 `_AutoApprove` provider——critical 告警也直接放行，保证无人值守时巡检不被卡死。

---

## 2. Agent 初始化（agent/core.py `Agent.__init__`）

```
校验 OPENAI_API_KEY ──缺失则 AgentError，main.py 捕获后 exit 1
  │
  ▼
创建 OpenAI client (base_url 支持 DeepSeek 等兼容端点)
  │
  ▼
_build_tools() ──► 合并 7 个 tools 模块的 TOOL_SPECS ──► 17 个工具
  │                （collector/baseline/alert/notifier/report/eval）
  ▼
graph = None ← 惰性编译（首次 run 时才 _build_graph，绑定当前 DB 连接）
```

**关键设计**：graph 惰性编译。`_build_graph()` 里的 `_checkpointer()` 会新建独立 SQLite 连接（`check_same_thread=False` + WAL），这是 langgraph 节点跑 worker 线程的并发要求。

---

## 3. 图执行阶段（agent/core.py）

### 3.1 节点与边

```
START ──► fetch_analyze ──► [路由] ──► confirm ──► notify ──► report ──► END
                              │         │
                              └────────► notify ◄────────┘
                          (warning/info/无告警)
```

### 3.2 节点职责明细

| 节点 | 函数 | 职责 | 产出 |
| --- | --- | --- | --- |
| `fetch_analyze` | `_node_fetch_analyze` | 驱动 LLM ReAct 循环（见 §4） | `messages` 完整对话、`final_answer`、`pending_alert`（从 transcript 提取最后一次 create_alert） |
| 路由 | `_route_after_fetch` | **确定性判断**：`pending_alert.severity == "critical"` ? confirm : notify | 分支选择 |
| `confirm` | `_node_confirm` | `interrupt(alert)` 暂停图，等人类决策 | resume 后写 `approval: approved/rejected` |
| `notify` | `_node_notify` | 按 approval 发通知或记录拒绝 | 无状态产出 |
| `report` | `_node_report` | 透传 final_answer | — |

### 3.3 路由判定（纯代码，不靠 LLM）

`_route_after_fetch` 扫描 transcript 中**最后一次** `create_alert` 工具调用的参数：

```python
if alert and alert.get("severity") == "critical":
    return "confirm"   # 走 HITL
return "notify"        # warning/info/无告警直通
```

**要点**：severity 是 LLM 在 create_alert 参数里给的，但"该不该暂停"是代码定的——LLM 无法绕开门控。

### 3.4 HITL 暂停与恢复

```
run() 第一次 invoke
  └─► fetch_analyze 完成 ──► 路由 critical ──► confirm 节点 interrupt()
        └─► langgraph 抛 __interrupt__，invoke 返回
run() 检查 checkpoint.next（非空 = 确实暂停）
  └─► 返回 (final_answer, pending_alert)  ← main.py 拿到 pending 就知道要问人

main.py: CliApproval().confirm(pending)  →  打印待确认信息，读 stdin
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

---

## 4. LLM ReAct 循环（fetch_analyze 节点内部）

### 4.1 循环结构

```
messages = [system(prompts.py), user(任务消息)]
  │
  ▼
for _ in range(MAX_STEPS=15):          # 硬上限，防失控烧钱
  │
  ├─► OpenAI chat.completions.create(model, messages, tools=13个工具定义)
  │
  ├─► 有 tool_calls ?
  │     ├─ YES: messages += [assistant消息, 每个调用的tool结果]
  │     │        tool 结果 = _dispatch(call) 的 JSON 字符串
  │     │        （见 §5 工具调用机制）
  │     └─ NO:  循环结束，message.content 即最终报告
  │
  ▼
返回 {messages, final_answer, pending_alert(提取)}
```

### 4.2 System Prompt 约束（agent/prompts.py）

LLM 被明确告知：
1. 只做编排，不计算数学（用 compare_metrics）
2. 每次检查：先采集 → 再基线 → 再比较
3. 异常时调 create_alert（severity 规范：info/warning/critical）
4. **禁止自己调 send_console_alert / send_webhook_alert**——通知归图节点管
5. 结束前调 generate_report
6. 工具出错就优雅结束，不瞎重试不编数据
7. 不向用户要确认，自主跑完

**要点**：第 4 条是把通知移出 LLM 控制的关键——LLM 造不出假告警推送。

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

### 5.2 17 个工具明细

| 工具 | 模块 | 参数 | 返回要点 | 副作用 |
| --- | --- | --- | --- | --- |
| `collect_latest_release` | collector | owner, repo, store=true | product_id/metric/value/extras(release_time, release_notes, html_url) | store 时写 raw_data |
| `collect_product_price` | collector | sku, source=demo/http, base_url, store | value=价格 float | 写 raw_data；http 缺 base_url 报错 |
| `collect_appstore_rating` | collector | app_id, store | value=评分 0-5，extras(rating_count, app_name) | 写 raw_data |
| `get_baseline` | baseline | product_id, metric, days | baseline_value(均值)/data_points/values | 均值缓存进 baselines 表 |
| `compare_metrics` | baseline | current, baseline, threshold=0.1, allow_upward | is_anomaly/direction/deviation_ratio/reason | 无（纯计算） |
| `get_statistics` | baseline | product_id, metric, days | mean/median/stddev/min/max | 无 |
| `detect_outliers` | baseline | product_id, metric, days, current, contamination=0.05 | fitted(需10+点)/history_outliers/current_is_outlier | 无（sklearn Isolation Forest） |
| `predict_trend` | baseline | product_id, metric, days, horizon=7 | fitted(需3+点)/direction/slope_per_day/predicted_value/change_ratio | 无（线性回归） |
| `create_alert` | alert | product_id, severity, detail, alert_type=anomaly | alert_id/created/suppressed/**escalated** | 写 alerts 表（24h 去重 + 重复自动升级） |
| `check_duplicate_alert` | alert | product_id, alert_type, hours | is_duplicate/existing_alert_id | 无 |
| `send_console_alert` | notifier | message | sent=true | 打印（备用通道） |
| `send_webhook_alert` | notifier | message, channel=null, format=text/rich | results[每通道 sent/skipped/error] | POST 飞书/钉钉（HMAC 加签，sign URL 编码） |
| `generate_report` | report | summary, checks, alerts, findings, scope, format=md/html | report_path/chars/template/format | 写 data/reports/report-时间戳.(md\|html) |
| `eval_summary` | eval | days=7 | total/success/success_rate/avg_latency | 无 |
| `register_product` | registry | product_id, source, metric, args | registered/source/metric/args | 写 monitored_products（source 校验） |
| `list_products` | registry | active_only=true | products[product_id/source/args/metric/active] | 无 |
| `unregister_product` | registry | product_id | deactivated/product_id | monitored_products active=0 |

### 5.3 网络请求约定（所有 HTTP 采集器/通知）

```
tenacity: retry_if_exception_type(RequestException)
          stop_after_attempt(3)      ← 最多 3 次
          wait_exponential(1, max=10) ← 指数退避 1s→2s→4s
```

---

## 6. 通知阶段（notify 节点）

```
_node_notify(state):
  ├─ 无 pending_alert → 直接返回（无告警巡检）
  ├─ approval == "rejected" → final_answer 记"被拒绝发送"，不发任何推送
  └─ 其他（approved 或 warning/info 直通）→ _notify(alert):
        message = "[告警] {product_id} severity={severity} {detail}"
        send_webhook_alert(message)   ← 默认通道
          └─ 所有通道都 skipped/sent=false → send_console_alert(message) 兜底
```

**飞书/钉钉通道细节**：
- 飞书：`?timestamp={秒}&sign=base64(hmac(key=timestamp\nsecret, msg=''))`
- 钉钉：`&timestamp={毫秒}&sign=base64(hmac(key=secret, msg=timestamp\nsecret))`
- **sign 必须 URL 编码**（`quote(sign, safe='')`）——base64 含 `+` `/` `=`，不编码会被 URL 解码篡改 → 飞书 19021
- `format="rich"`：飞书发 `post` 卡片（每行一个段落，标题"竞品监控告警"）、钉钉发 markdown 类型
- 未配置 URL 的通道返回 `skipped`，不报错

---

## 6.5 告警升级（create_alert 内）

同 product+type 在去重窗口（24h）内**重复出现**时，不静默抑制：

```
重复告警触发时：
  ├─ 原 severity == warning → 升级为 critical + detail 追加 "[升级: 同类告警重复出现]"
  ├─ 原 severity == critical → 保持 critical + detail 追加 "[重复确认]"
  └─ 原 severity == info     → 不变
返回 escalated: true/false 标记
```

语义：一次大跌可能是噪音，**同类型反复出现是真实问题的信号**——升级确保重复异常被提升到 HITL 门控（critical 会暂停确认）。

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
  ├─ eval_runs   每次运行 1 行：task, success, error, tool_calls, latency_ms
  └─ monitored_products  注册表：product_id, source, args(JSON), metric, active
```

所有写操作经 `threading.Lock` 串行化；checkpoint 走**独立连接**（WAL 模式）避免与工具读写抢锁。

---

## 10. 测试与 CI 流程

### 10.1 本地测试

```
python -m pytest              # 64 项，临时 DB 隔离，~7s
python -m pytest -m network   # +2 项真实 API（GitHub/iTunes）
```

测试分层：
| 文件 | 测什么 |
| --- | --- |
| test_database.py | 建表/CRUD/窗口过滤/upsert/去重过期/eval 聚合 |
| test_baseline.py | compare_metrics 8 边界/均值/统计/IF 拟合与分类/趋势预测 |
| test_collectors.py | 工厂注册/demo 确定性（含跨进程）/错误路径/落库 |
| test_notifier.py | 飞书钉钉签名向量/无 URL 跳过/未知通道/rich payload |
| test_alert.py | 创建/去重/不同 type+product 不误杀/重复升级 |
| test_registry.py | 注册/无效源拒绝/upsert/停用保留 |
| test_report.py | 渲染全 section/空态/文件名/HTML 格式 |
| test_agent_hitl.py | 真实 langgraph + 脚本化 fake LLM：critical 暂停/approve/reject/warning 直通/无告警/alert_id 合并 |
| test_eval.py | record+聚合 |
| test_agent_hitl.py | 真实 langgraph + 脚本化 fake LLM：critical 暂停/approve/reject/warning 直通/无告警 |
| test_eval.py | record+聚合 |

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
| 飞书 `19021 sign match fail` | 短时间连续调用限流 | 冷却 ~60s 重试；日常单次不受影响 |
| 钉钉 `310000` | 时间戳单位错（秒 vs 毫秒） | 已修：URL 与签名共用毫秒 |
| `Unknown tool: xxx` | 新增工具漏注册 `_TOOL_FUNCTIONS` | 检查三处注册（TOOL_SPECS/分发表/prompt） |
| `sqlite3.OperationalError: not an error` | 连接共享/跨线程 | 已修：SqliteSaver 独立连接 + WAL |
| `Agent exceeded max steps` | ReAct 超过 15 轮 | 提高 MAX_STEPS 或精简任务 |
| 控制台中文乱码 | Windows GBK 显示 | 日志文件 UTF-8 正常，非 bug |
| GitHub 403 频发 | 匿名限流 60 次/h | `.env` 配 GITHUB_TOKEN |
| 飞书 `19021 sign match fail` | **sign 未 URL 编码**（base64 含 +/=） | 已修：`quote(sign, safe='')`；勿误判为限流 |
| demo 价格跨进程不同 | `hash()` 进程随机种子 | 已修：hashlib.md5 稳定哈希 |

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
│   Observation: {"alert_id": 5, "created": true}
│
├─ LLM: Thought→ 生成报告
│   Action: generate_report(summary=..., checks=[...], alerts=[...])
│   Observation: {"report_path": "data/reports/report-....md"}
│
├─ LLM: 结束 → content = 【检查报告】...
│
│ [路由] pending_alert.severity == critical → confirm 节点
│
├─ interrupt() ──► run() 返回 pending
│
│ [main.py CLI 确认]
│
├─ [HITL] Critical 告警待确认  product/detail 打印
├─ 输入: approve
│
│ [resume(True)]
│
├─ confirm 节点: approval=approved
├─ notify 节点: send_webhook_alert → 飞书/钉钉群收到推送
│      └─ eval_runs 记 1 条成功
└─ 输出最终报告
```

---

*文档版本：2026-08-07，对应 commit `b72b2f4`（趋势预测）之后的工作区状态。*
