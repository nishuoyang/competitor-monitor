# AGENTS.md

This file provides guidance to Codex (Codex.ai/code) when working with code in this repository.

## 会话入口

先读 `docs/project-overview.md`。它是回答“这是什么系统、怎么组织、怎么跑、怎么验证、现在做到哪了”的 canonical 入口，并记录当前完成度和已知限制。本文保留 Codex 工作时必须遵守的架构、注册和并发约束。

## 项目定位

竞品监控 Agent：LLM（OpenAI 兼容 API）只做决策和编排，所有精确计算与数据操作由确定性代码完成。禁止让 LLM 做数学运算或直接读写数据库。

## 常用命令

```bash
pip install -r requirements.txt      # 安装依赖
cp .env.example .env                 # 首次配置（填入 OPENAI_API_KEY；/v1 还需 API_KEYS）
python main.py --repo "facebook/react" --check   # 手动巡检一个仓库（主入口）
python main.py --task "..."          # 自由任务
python main.py --schedule            # 定时巡检（默认每日，可 --interval-minutes N）
python main.py --serve               # Web 管理台（本地 HITL + 调度）
uvicorn api.app:create_app --factory --port 8080 # 对外 REST API（/v1，默认要 API Key）
docker compose up -d                 # 容器化起 API（数据挂载 ./data）
python -m pytest                     # 默认 497 项本地测试，8 项网络测试跳过
python -m pytest -m network          # 真实 API / Feed / Sitemap / JSON-LD
python -m scripts.dump_openapi       # 契约变更后重生成 OpenAPI 快照
```

测试使用 pytest。默认测试不访问真实外部服务；端到端验证仍需运行 `python main.py --repo ... --check`。完整状态见 `docs/project-overview.md`。

**测试必须隔离数据库**：任何会落库的测试（`PendingRegistry` / `TaskRunner` / `agent.run` / `runner.submit_check` / `run_daily_check` / `dispatch("register_product"...)`）都要带 `tmp_db` fixture（或依赖它的 `client`）。2026-11-28 清理过一次：`test_hitl.py` 五个测试和两个写注册表/调度记录的测试漏了隔离，一个多月往真实 `data/monitor.db` 写了 228 条孤儿 `hitl_pending` 和若干垃圾产品。`test_db_touching_tests_use_tmp_db_fixture` 现在用 AST 守住这条纪律。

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
  （内存 + hitl_pending 表持久化，重启按 thread_id 恢复；超时 30min 自动
  reject 并写 alert_decisions） → /api/hitl/pending 轮询（含倒计时/影响面/
  超时后果） → 按告警粒度选 verdict 后 registry.decide() 一次性提交 → notify
  推送（拒 critical 不连坐同批 warning）。报告写 reports 表并在 /reports 预览。
  含 product_id 的端点一律用 query 参数
  （uvicorn 会把 %2F 预解码为 /，路径参数不可靠）。调度器在 web 进程内为
  BackgroundScheduler（CLI --schedule 为 BlockingScheduler，行为不变）。
  CLI 与 Web 共用 scheduler/schedule.py 的触发器策略：默认 CronTrigger
  （SCHEDULE_HOUR:MINUTE），SCHEDULE_INTERVAL_MINUTES>0 时切 IntervalTrigger
  （固定时钟锚点或 SCHEDULE_START_NOW=1 的启动分钟锚点，均按整分钟对齐）。
  Web 概览页可在前端保存定时设置：写入 scheduler_settings 表并调用
  apply_web_schedule() 即时重建调度任务；CLI --schedule 仍读 env/CLI 参数。

### 对外 REST API（api/ + service/）

```
HTTP → api/      只做协议转换：API Key 鉴权、限流、request_id、错误封套、schema
     → service/  用例编排：run 生命周期、审批、产品、告警、幂等、状态映射
     → tools/ storage/ scheduler/   既有确定性实现（业务逻辑未改）
```

- **分层硬约束**：`api/` 只能 import `service/`，由 `tests/test_api_layer_boundary.py` 扫 AST 守住；`webapp/api.py` 也改调 `service/`，`webapp/hitl.py` 只剩兼容导入。`RateLimiter` 在 `service/rate_limit.py`（api 不能反向 import webapp）
- **状态映射**：`agent_runs.status` 内部枚举**不改**，`service/jobstore.py::to_public_status` 映射成 queued/running/waiting_hitl/succeeded/failed/cancelled；`rejected` 刻意映射为 `succeeded`（拒的是"发通知"，不是巡检本身）
- **预创建 run 行**：`POST /v1/runs` 先写 `status='created'` 再入队，提交返回的 run_id 立刻可查；worker 用 `Database.start_agent_run()` 的 `ON CONFLICT` 把它翻成 running，保留预创建时的 created_at/source/idempotency_key
- **协作式取消**：置 `cancel_requested_at` 后由 `Agent.run(cancel_check=...)` 在每个 ReAct 迭代前检查；`waiting_hitl` 的取消不 resume 图，只关闭 `hitl_pending`（否则超时循环会把终态改写成 rejected）
- **幂等**：`api_idempotency` 表 + 条件 UPSERT（UNIQUE 由 SQLite 单写者保证）；同 key 并发只产生 1 个 run，重放返回 200 + 同一 run_id，异体返回 400
- **鉴权**：`API_AUTH_ENABLED` 默认 True；没配 `API_KEYS` 时**失败关闭**。守卫是挂在 `/v1` router 上的 FastAPI 依赖，所以 `/livez` `/readyz` `/docs` 不受影响
- **SSE 是降级实现**：只推 status/hitl/done/error，没有 tool_call 级事件（`graph.invoke` 拿不到 custom stream）；细节靠轮询 `GET /v1/runs/{id}`
- 契约变更后跑 `python -m scripts.dump_openapi`；`tests/test_api_openapi_snapshot.py` 会拦住静默漂移

### 工具注册机制（P1-4 起收敛到单一 ToolRegistry）

- `tools/tool_registry.py` 是唯一能力边界注册表：`ToolSpec` 声明 name / schema / handler / `side_effect_level`(read|write|notify) / `llm_visible` / `untrusted_output`
- `_build_tools()` 返回 `default_registry().llm_specs()`；`_dispatch()` 走 `registry.dispatch()`；`_TOOL_FUNCTIONS` 保留为 `default_registry().handlers()` 派生的兼容层（不再是第二份手写分发表）
- 工具函数的 docstring 应写清用途，作为 Function Calling 的 description
- **⚠️ 通知工具结构性不可见**：两个通知工具注册为 `side_effect_level=notify`，`register()` 强制 `llm_visible=False`；`llm_visible_names()` 永不含它们，回归测试锁定 19 个可见工具。通知仍由 `_notify()` 节点直接调用 Python 函数完成
- **write 类工具默认走 HITL 门控**：`register_product` / `unregister_product` 在无 `allow_write=True` 时返回 `requires_hitl`，防止不可信采集内容诱导 LLM 写注册表
- **采集工具的参数锁死**：`ToolSpec.locked_args` 在 dispatch 时覆盖模型传参；5 个写 raw_data 的采集工具锁 `store=True`，schema 也不再暴露该参数。起因是 2026-11-28 实测本地小模型主动传 `store:false`，采集成功但一行没落库，30 天基线永远为空
- 外部采集工具的返回值打 `_untrusted` / `_data_boundary` 数据隔离标记；dispatch 异常统一记 logging warning
- 已注册 LLM 可见工具（19 个）：collect_*(6)、get_baseline/compare_metrics/compare_version_change/get_statistics/detect_outliers/predict_trend、create_alert/check_duplicate_alert、generate_report、eval_summary、register_product/list_products/unregister_product
- 仅内部工具（2 个）：send_console_alert、send_webhook_alert（由 `_notify()` 直接调用，不走 Function Calling）

### 新增数据源（策略模式，两处注册）

1. `collectors/` 下继承 `Collector`（`base.py`），实现 `collect()`，设 `source` 名；在 `base.py` 的 `_collector_classes()` 工厂注册
2. `tools/collector.py` 加对应工具函数 + 注册进该模块 `TOOL_SPECS`
3. `tools/tool_registry.py` 的 `_handler_map()` 加 name→handler 映射（**漏了这步 = Agent 报 Unknown tool**）；schema / dispatch / 兼容层由注册表自动生成
- 返回统一格式 `{"product_id", "metric", "value", "collected_at"}`；`product_id` 用 `"<source>:<id>"`（如 `github:facebook/react`、`ecommerce:P1001`、`appstore:284882215`）
- 已注册源（6 个）：`github`（GitHub Release API）、`ecommerce_demo`（确定性模拟价格，按 sku+日期种子）、`ecommerce_http`（通用价格端点 GET /products/{sku}/price → {"price": float}）、`ecommerce_feed`（CSV/JSON/XML 商品 Feed）、`ecommerce_jsonld`（商品详情页 JSON-LD）、`appstore`（iTunes Search API lookup）
- Sitemap 发现通过 `collectors/sitemap.py` 与 `discover_sitemap_urls` 工具提供，不是产品注册源。

### 状态与并发

- SQLite 单连接 + `threading.Lock`（`storage/database.py`），进程内通过 `tools/helpers.get_db()` 共享单例
- 网络请求统一 tenacity 指数退避（3 次上限）
- **LLM 超时与巡检并发按端点自适应**：`config.py::_is_local_llm_endpoint()` 判断 `OPENAI_BASE_URL` 是否本机，本地端点默认 `LLM_TIMEOUT_SECONDS=300` + `CHECK_MAX_WORKERS=1`（单卡并发只会在 GPU 上排队，把每次调用拖过超时线，4 路并发实测全部 60s 超时），云端默认 60s / 4。`.env` 可显式覆盖；`TaskRunner(max_workers=None)` 取 `config.CHECK_MAX_WORKERS`
- Agent 是 **langgraph 图**（`agent/core.py`）：`fetch_analyze → explain → (route) → confirm/notify → report`。`explain` 是尽力而为节点：搜索 provider 默认关闭，生成失败不影响告警送达，解释不进入任何判定分支。LLM 在 `_node_fetch_analyze` 的 ReAct 循环里只采集+创建告警，**不发送通知**（通知工具不在 tools 列表里，LLM 看不到）；`notify` 节点按 `interrupt()` 的 resume 值决定发不发
- **SQLite 并发坑**：langgraph 节点在 worker 线程运行，SqliteSaver 必须用**独立连接**（`check_same_thread=False` + `PRAGMA journal_mode=WAL`，见 `_checkpointer`）。共享 Database 连接会触发 `sqlite3.OperationalError: not an error`（flaky），普通连接会触发跨线程错误
- **HITL 门控**：路由节点检查 `pending_alerts` 列表，只要**任何一条** `severity==critical` 就走 `confirm` 节点暂停（`interrupt()`），warning/info 自动通知。LLM 在 `create_alert` 参数里自报 severity，但如果 DB 层升级为 critical，`_all_created_alerts` 会用 `current_severity` 覆盖 LLM 传入的值，确保升级后的告警也走 HITL。CLI 确认在 `main.py` 的 `CliApproval`（展示所有 critical 告警列表）；调度器用默认 auto-approve
- **P1-3**：每次 `run()` 生成 ULID 风格 `run_id` 与 `thread-<run_id>` 线程（不再用任务文本哈希——定时任务文本固定会让所有轮次共用 checkpoint），`agent_runs` 表记录状态机。确认后 `resume(decision, *, thread_id=None, task=None)` 恢复 checkpoint（SqliteSaver 持久化），重启恢复的 run 传 `hitl_pending.thread_id` + 原 task 用全新 Agent 实例恢复；resume 值可为 bool（整批）或 `{"decision", "alert_decisions"}`（按告警粒度）。MAX_STEPS 耗尽不再抛错吞告警，仍走 notify/report 并标 failed；`_all_created_alerts` 按 `tool_call_id` 配对
- 新增工具注册规则：所属模块 `TOOL_SPECS` + `tools/tool_registry.py::_handler_map()`（+ 若需 agent 调用则 prompt 提及）。**通知工具例外**——注册为 notify 级且结构性地 `llm_visible=False`，由 `_notify()` 直接调用。漏注册 = Agent 报 `Unknown tool`；`llm_visible` 集合由测试断言永不含 notify 类
- 趋势预测：`tools/baseline.py` `predict_trend`（线性回归预测 horizon 天后值 + 方向 + 变化率；3+ 数据点；对非法日期容错跳过）
- **产品注册表**：`monitored_products` 表（product_id/source/args/metric/active）。调度器遍历注册表生成巡检任务；`--register/--unregister/--list-products` CLI 管理。新增数据源后记得把 source 加进 registry TOOL_SPECS 的 enum
- **告警升级**：同 product+type 在去重窗口内重复出现，warning 自动升 critical（detail 追加 [升级] 标记，返回 `current_severity: "critical"`）；critical 重复追加 [重复确认]；info 不升
- **pending_alerts 是列表**：`_all_created_alerts` 收集**所有** create_alert 调用（不是只取最后一条），每条都合并 DB 响应的 alert_id/suppressed/escalated/current_severity。路由检查列表中是否有 critical
- **升级告警只通知一次（P1-5）**：`create_alert_atomic` 返回 `should_notify`；`_node_notify` 跳过 `suppressed=True AND should_notify=False` 的告警。warning→critical 的首次升级为 True，之后的重复确认（含 critical 重复）为 False，旧 transcript 形状回退到 `escalated`
- 统计异常检测：`tools/baseline.py` `detect_outliers`（Isolation Forest，需 10+ 历史数据点否则返回 fitted=False；`current` 参数可判当前值是否离群）
- 自动化评估：每次 `Agent.run()`/`resume()` 完成后自动写 `eval_runs` 表（task/success/error/tool_calls/latency_ms）；`eval_summary` 工具查成功率。失败路径（异常抛出）也记录 success=False
- 结构化报告：`tools/report.py` 渲染 `templates/report.md.j2`（或 `report.html.j2`，`format=html` 出带样式可分享的页面），落盘 `data/reports/`。agent 巡检结束会自动调用 generate_report（prompt 规则 5）
- 富文本推送：`send_webhook_alert(format="rich")` —— 飞书发 `post` 卡片（每行一段落），钉钉发 markdown。`_notify()` 默认用 rich 格式
- 通知审计：`_notify()` 每次发送后写 `notification_logs` 表（alert_id/product_id/channel/success/error/message/sent_at），可查 `notification_summary(days)` 统计成功率

### 关键约束

- `compare_metrics` 是唯一数值比较入口，版本号等字符串指标由 LLM 目测判断（`get_baseline` 对非数值返回 baseline=None）
- **基线语义（刻意保留）**：`get_baseline` 均值**包含本次刚采集的观测**（流程是采集先入库、再查基线），因此数值偏离会被轻微稀释——历史点少时明显（3 个点时真实 -40% 显示约 -33%），30 天数据积累后影响可忽略（真实 -40% 显示约 -39%）。这是被测过的既有行为（test_get_baseline_mean）。改动会波及核心比较语义、baselines 缓存、三源测试与文档，收益仅在冷启动期，故**不改**；版本字符串的同类问题已由 `compare_version_change`（与上一次观测比）单独解决，不受此影响 P1-5 起另有**可选** `get_baseline(mode="ewma")` 灰度策略（更贴近近期、缓解大促误报），默认仍为 mean 且 baselines 缓存只由 mean 更新，未推翻本条被测行为。
- **GitHub release 告警规则**（prompt 规则 3）：采集后用 `compare_version_change`（`tools/baseline.py`，确定性版本比较，与上一次观测比）判定——upgrade → info 级告警（`alert_type="version_upgrade"`）；downgrade → critical（`version_drop`）；same/first → 不告警；unknown → LLM 目测。**注意 `get_baseline` 包含刚采集的当前值，无法检出升级**，GitHub release 巡检必须用 `compare_version_change`。info 级直通 notify，不走 HITL
- 告警去重（P1-5）：`create_alert` 调 `Database.create_alert_atomic()`，SELECT + INSERT + 升级在**单事务单锁**内完成，4 线程并发只产生 1 行；同 product+type 在 `DEDUP_WINDOW_HOURS`（默认24h）内去重。负价 / 缺失 / 极端跳变由 `tools/data_quality.py` 在入库前拒收并写 `data_quality`；`compare_metrics` 基线为 0 时不再输出 Infinity
- 当前已实现：CLI/Web APScheduler、Jinja2 Markdown/HTML 报告、Isolation Forest 离群检测、SQLite checkpoint 恢复、通知审计、运行评估、告警解释和 App Store 实时评分
- 当前限制：Web 管理台鉴权默认关闭（`WEB_AUTH_ENABLED=0`），只应绑定 `127.0.0.1`；`/v1` 的 SSE 只有 status/hitl/done/error（无 tool_call），`/runs/{id}/report` 与 `/alerts` 未实现（表缺 `run_id`）；run 无租约，kill 后 `running` 不自动收敛；外部搜索 provider 默认关闭；pending HITL 可跨重启恢复但依赖 checkpoint 未被清理；已有 `Dockerfile` + `docker compose`（单机单实例），但没有生产编排 / 集中式日志
- 阶段 2 已补：`/healthz` + `/api/runs` 真实成本指标、`schema_version` 版本化迁移（WAL + busy_timeout）、`query_alerts` 批量消 N+1、`query_raw(limit=)` 与 `cleanup_raw_data()` TTL、`scheduler_runs` 执行/补跑记录与显式 job_defaults、CLI/Web 共用 `SCHEDULE_HITL_POLICY`；`get_baseline(mode="ewma")` 为可选灰度，均值默认语义不变；`python -m scripts.eval_alert_quality` 可复跑 golden set
- 阶段 3 已补：出站 SSRF 防护（私网/回环/元数据 IP 拒绝、禁重定向、2 MiB 上限、可选 allowlist）、`webapp/security.py` 可选 token 鉴权 + CSRF + 限流（默认关闭）、`config.py` 校验层（`ConfigError` 带字段名）与死配置清理、3 篇 ADR + README Mermaid 图、`pytest.ini --strict-markers`、CI coverage/ruff/mypy/timeout 门禁、GitHub 采集器离线套件与通知签名变异测试

## 环境注意事项

- **Windows + Steam++ 加速器会劫持 443 并注入自签证书**，导致 requests 报 `CERTIFICATE_VERIFY_FAILED`（curl 正常是假象）。遇到先查进程（`Steam++.Accelerator`）再退出，**禁止用 `verify=False` 绕过**（会泄露 GITHUB_TOKEN 给中间人）
- **飞书 19021 的根因是 sign 未 URL 编码**：base64 签名含 `+` `/` `=`，直接拼 query 会被解码篡改 → 验签失败。已修（`quote(sign, safe='')`，飞书+钉钉都改）。别再误判为"限流/风控"——之前 2 小时排查就是被这个误导
- **飞书/钉钉签名必须每次重试刷新**：tenacity 指数退避最大 10s，旧签名可能过期。已修：`_signed_post_feishu` / `_signed_post_dingtalk` 在重试循环内生成 timestamp + sign（见 `tools/notifier.py`）。**不要改回在重试外生成签名**
- 文件均为 UTF-8 中文注释/文案；Windows 控制台 GBK 下 print 中文可能乱码，属显示问题非 bug
- `data/monitor.db`、`.env` 不入库（.gitignore 已配）
