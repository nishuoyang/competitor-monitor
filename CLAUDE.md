# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目定位

竞品监控 Agent：LLM（OpenAI 兼容 API）只做决策和编排，所有精确计算与数据操作由确定性代码完成。禁止让 LLM 做数学运算或直接读写数据库。

## 常用命令

```bash
pip install -r requirements.txt      # 安装依赖
cp .env.example .env                 # 首次配置（填入 OPENAI_API_KEY）
python main.py --repo "facebook/react" --check   # 手动巡检一个仓库（主入口）
python main.py --task "..."          # 自由任务
python main.py --schedule            # 定时巡检（默认每日，可 --interval-minutes N）
```

无测试框架。验证方式：`python main.py --repo ... --check` 跑通闭环，或 `python -c` 冒烟测工具函数。

## 架构（多文件才能看清的部分）

### 数据流

```
collect_latest_release (GitHub API, tenacity 重试×3)
  → raw_data 表（每次采集落库，统一格式 {"product_id","metric","value","collected_at"}）
  → get_baseline(product_id, metric, days) 算均值基线（缓存进 baselines 表）
  → compare_metrics(current, baseline, threshold) 纯代码比较，返回 is_anomaly
  → 异常时 create_alert（同 product+type 24h 自动去重；warning 重复自动升 critical，返回 current_severity）
  → 路由节点检查 pending_alerts 列表里是否有 severity==critical
  → critical 走 confirm 节点 interrupt() 暂停；warning/info 直通 notify
  → _notify() 直接调用 notifier_tools.send_webhook_alert(message, format="rich")
  → 每次发送结果写 notification_logs 表（channel/success/error/message）
  → Webhook 全失败时 fallback 到 send_console_alert + 记录 console 日志
```

Web 管理台（webapp/，python main.py --serve）：
  UI 触发（手动/调度） → TaskRunner 线程池（每次巡检新建独立 Agent 实例，
  避开 resume() 绑定 _last_message 的互踩） → critical 中断登记 PendingRegistry
  （内存 + 超时 30min 自动 reject） → /api/hitl/pending 轮询 → approve/reject
  调 agent.resume() → notify 推送。含 product_id 的端点一律用 query 参数
  （uvicorn 会把 %2F 预解码为 /，路径参数不可靠）。调度器在 web 进程内为
  BackgroundScheduler（CLI --schedule 为 BlockingScheduler，行为不变）。
  CLI 与 Web 共用 scheduler/schedule.py 的触发器策略：默认 CronTrigger
  （SCHEDULE_HOUR:MINUTE），SCHEDULE_INTERVAL_MINUTES>0 时切 IntervalTrigger
  （固定时钟锚点或 SCHEDULE_START_NOW=1 的启动分钟锚点，均按整分钟对齐）。
  Web 概览页可在前端保存定时设置：写入 scheduler_settings 表并调用
  apply_web_schedule() 即时重建调度任务；CLI --schedule 仍读 env/CLI 参数。

### 工具注册机制（新增工具必须同时改两处，通知工具例外）

- `agent/core.py` 里 `_build_tools()` 合并各 tools 模块导出的 `TOOL_SPECS`（OpenAI 格式函数定义）成 OpenAI `tools` 参数
- `_TOOL_FUNCTIONS` 分发表把工具名映射到实际函数（**kwargs 调用）
- 工具函数的 docstring 应写清用途，作为 Function Calling 的 description
- **⚠️ 通知工具（`notifier_tools`）故意不注册**：`_build_tools()` 里不包含 `notifier_tools`，`_TOOL_FUNCTIONS` 里也没有 `send_console_alert` / `send_webhook_alert`。这是**安全设计**——LLM 看不到通知工具就不可能绕过 HITL 门控自行发通知。通知由 `_notify()` 节点直接调用 Python 函数完成
- 已注册 LLM 可见工具（16 个）：collect_*(3)、get_baseline/compare_metrics/compare_version_change/get_statistics/detect_outliers/predict_trend、create_alert/check_duplicate_alert、generate_report、eval_summary、register_product/list_products/unregister_product
- 仅内部工具（2 个）：send_console_alert、send_webhook_alert（由 `_notify()` 直接调用，不走 Function Calling）

### 新增数据源（策略模式，两处注册）

1. `collectors/` 下继承 `Collector`（`base.py`），实现 `collect()`，设 `source` 名；在 `base.py` 的 `_collector_classes()` 工厂注册
2. `tools/collector.py` 加对应工具函数 + 注册进该模块 `TOOL_SPECS`
3. `agent/core.py` 的 `_TOOL_FUNCTIONS` 分发表加映射（**漏了这步 = Agent 报 Unknown tool**）
- 返回统一格式 `{"product_id", "metric", "value", "collected_at"}`；`product_id` 用 `"<source>:<id>"`（如 `github:facebook/react`、`ecommerce:P1001`、`appstore:284882215`）
- 已注册源：`github`（GitHub Release API）、`ecommerce_demo`（确定性模拟价格，按 sku+日期种子）、`ecommerce_http`（通用价格端点 GET /products/{sku}/price → {"price": float}）、`appstore`（iTunes Search API lookup）

### 状态与并发

- SQLite 单连接 + `threading.Lock`（`storage/database.py`），进程内通过 `tools/helpers.get_db()` 共享单例
- 网络请求统一 tenacity 指数退避（3 次上限）
- Agent 是 **langgraph 图**（`agent/core.py`）：`fetch_analyze → (route) → confirm/notify → report`。LLM 在 `_node_fetch_analyze` 的 ReAct 循环里只采集+创建告警，**不发送通知**（通知工具不在 tools 列表里，LLM 看不到）；`notify` 节点按 `interrupt()` 的 resume 值决定发不发
- **SQLite 并发坑**：langgraph 节点在 worker 线程运行，SqliteSaver 必须用**独立连接**（`check_same_thread=False` + `PRAGMA journal_mode=WAL`，见 `_checkpointer`）。共享 Database 连接会触发 `sqlite3.OperationalError: not an error`（flaky），普通连接会触发跨线程错误
- **HITL 门控**：路由节点检查 `pending_alerts` 列表，只要**任何一条** `severity==critical` 就走 `confirm` 节点暂停（`interrupt()`），warning/info 自动通知。LLM 在 `create_alert` 参数里自报 severity，但如果 DB 层升级为 critical，`_all_created_alerts` 会用 `current_severity` 覆盖 LLM 传入的值，确保升级后的告警也走 HITL。CLI 确认在 `main.py` 的 `CliApproval`（展示所有 critical 告警列表）；调度器用默认 auto-approve
- 确认后 `resume(decision)` 用 thread_id（按任务消息 hash）恢复 checkpoint（SqliteSaver 持久化）
- 新增工具注册规则：tools 模块 `TOOL_SPECS` + `agent/core.py` `_TOOL_FUNCTIONS` 分发表 + （若需 agent 调用）prompt 提及。**通知工具例外**——`notifier_tools` 不加进 `_build_tools()` 和 `_TOOL_FUNCTIONS`，由 `_notify()` 直接调用。漏注册 = Agent 报 `Unknown tool`；错注册通知工具 = LLM 可绕过 HITL
- 趋势预测：`tools/baseline.py` `predict_trend`（线性回归预测 horizon 天后值 + 方向 + 变化率；3+ 数据点；对非法日期容错跳过）
- **产品注册表**：`monitored_products` 表（product_id/source/args/metric/active）。调度器遍历注册表生成巡检任务；`--register/--unregister/--list-products` CLI 管理。新增数据源后记得把 source 加进 registry TOOL_SPECS 的 enum
- **告警升级**：同 product+type 在去重窗口内重复出现，warning 自动升 critical（detail 追加 [升级] 标记，返回 `current_severity: "critical"`）；critical 重复追加 [重复确认]；info 不升
- **pending_alerts 是列表**：`_all_created_alerts` 收集**所有** create_alert 调用（不是只取最后一条），每条都合并 DB 响应的 alert_id/suppressed/escalated/current_severity。路由检查列表中是否有 critical
- **升级告警重新通知**：`_node_notify` 只跳过 `suppressed=True AND escalated=False` 的告警（纯去重，已通知过）；`escalated=True` 的告警即使 suppressed 也会重新通知（因为是升级告警）
- 统计异常检测：`tools/baseline.py` `detect_outliers`（Isolation Forest，需 10+ 历史数据点否则返回 fitted=False；`current` 参数可判当前值是否离群）
- 自动化评估：每次 `Agent.run()`/`resume()` 完成后自动写 `eval_runs` 表（task/success/error/tool_calls/latency_ms）；`eval_summary` 工具查成功率。失败路径（异常抛出）也记录 success=False
- 结构化报告：`tools/report.py` 渲染 `templates/report.md.j2`（或 `report.html.j2`，`format=html` 出带样式可分享的页面），落盘 `data/reports/`。agent 巡检结束会自动调用 generate_report（prompt 规则 5）
- 富文本推送：`send_webhook_alert(format="rich")` —— 飞书发 `post` 卡片（每行一段落），钉钉发 markdown。`_notify()` 默认用 rich 格式
- 通知审计：`_notify()` 每次发送后写 `notification_logs` 表（alert_id/product_id/channel/success/error/message/sent_at），可查 `notification_summary(days)` 统计成功率

### 关键约束

- `compare_metrics` 是唯一数值比较入口，版本号等字符串指标由 LLM 目测判断（`get_baseline` 对非数值返回 baseline=None）
- **基线语义（刻意保留）**：`get_baseline` 均值**包含本次刚采集的观测**（流程是采集先入库、再查基线），因此数值偏离会被轻微稀释——历史点少时明显（3 个点时真实 -40% 显示约 -33%），30 天数据积累后影响可忽略（真实 -40% 显示约 -39%）。这是被测过的既有行为（test_get_baseline_mean）。改动会波及核心比较语义、baselines 缓存、三源测试与文档，收益仅在冷启动期，故**不改**；版本字符串的同类问题已由 `compare_version_change`（与上一次观测比）单独解决，不受此影响
- **GitHub release 告警规则**（prompt 规则 3）：采集后用 `compare_version_change`（`tools/baseline.py`，确定性版本比较，与上一次观测比）判定——upgrade → info 级告警（`alert_type="version_upgrade"`）；downgrade → critical（`version_drop`）；same/first → 不告警；unknown → LLM 目测。**注意 `get_baseline` 包含刚采集的当前值，无法检出升级**，GitHub release 巡检必须用 `compare_version_change`。info 级直通 notify，不走 HITL
- 告警去重：`create_alert` 内部查 `alerts` 表同 product+type 在 `DEDUP_WINDOW_HOURS`（默认24h）内是否已有
- 阶段2预留：`scheduler/job.py`（已实现，`--schedule` 启动每日/分钟间隔巡检）、Jinja2 报告、Isolation Forest 均未实现

## 环境注意事项

- **Windows + Steam++ 加速器会劫持 443 并注入自签证书**，导致 requests 报 `CERTIFICATE_VERIFY_FAILED`（curl 正常是假象）。遇到先查进程（`Steam++.Accelerator`）再退出，**禁止用 `verify=False` 绕过**（会泄露 GITHUB_TOKEN 给中间人）
- **飞书 19021 的根因是 sign 未 URL 编码**：base64 签名含 `+` `/` `=`，直接拼 query 会被解码篡改 → 验签失败。已修（`quote(sign, safe='')`，飞书+钉钉都改）。别再误判为"限流/风控"——之前 2 小时排查就是被这个误导
- **飞书/钉钉签名必须每次重试刷新**：tenacity 指数退避最大 10s，旧签名可能过期。已修：`_signed_post_feishu` / `_signed_post_dingtalk` 在重试循环内生成 timestamp + sign（见 `tools/notifier.py`）。**不要改回在重试外生成签名**
- 文件均为 UTF-8 中文注释/文案；Windows 控制台 GBK 下 print 中文可能乱码，属显示问题非 bug
- `data/monitor.db`、`.env` 不入库（.gitignore 已配）
