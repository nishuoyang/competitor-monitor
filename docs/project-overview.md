# 项目概览与当前状态

本文是新会话、Codex/Claude 和项目新人理解 competitor-monitor 的 canonical 入口。
需要快速回答“这是什么系统、怎么组织、怎么跑、怎么验证、现在做到哪了”时，先读本文，
再按需要进入 README、架构代码或专项文档。

最后核对日期：2026-11-28（阶段 0–4 优化项 + API 服务化改造已实施）。

## 一句话定义

competitor-monitor 是一个多源竞品监控 Agent：LLM 只负责决策和编排，所有采集结果、
数值比较、告警去重、通知发送、报告生成和评估落库都由确定性 Python 代码完成。

## 它现在能做什么

- 监控 GitHub Release、电商 Demo/HTTP 价格、商品 Feed、JSON-LD 商品页、Sitemap 发现和 App Store 评分。
- 使用 30 天基线、确定性阈值比较、Isolation Forest 和趋势预测识别异常。
- 对同类告警执行 24 小时去重，并将重复 warning 升级为 critical。
- 对 critical 告警执行 HITL 人工确认，approve 后才发送通知。
- 通过飞书、钉钉发送富文本通知；Webhook 全失败时回退到控制台并写审计日志。
- 生成 Markdown/HTML 报告，记录每次运行的 success、collection_ok、延迟和错误摘要。
- 通过 CLI 或 FastAPI Web 管理台手动巡检、配置产品注册表、设置每日/间隔调度和处理 HITL。
- 在 Web 管理台独立展示 App Store 实时评分，30 秒采集，不经过 Agent 或 LLM。
- 在 `/reports` 查看历次巡检报告列表、隔离预览与「本次 vs 上次」差异；历史报告首次访问时自动回填索引。
- HITL 决策按告警粒度审批，重启后可恢复，approve / reject / 超时均写入 `alert_decisions` 审计表。
- 每次巡检有独立 `run_id` 与状态机；`/healthz` 与 `/api/runs` 可查延迟、工具调用数与 token 成本；`python -m scripts.eval_alert_quality` 离线回放告警质量基准。
- 通过 `/v1` 异步提交巡检（立即返回 202 + `Location`）、查询/取消 run、订阅 SSE 事件、用 HTTP 处理审批；`/v1` 默认要求 API Key，`Idempotency-Key` 保证调度重试不重复巡检。

## 系统如何组织

| 层 | 位置 | 职责 |
| --- | --- | --- |
| 入口 | `main.py` | CLI 参数、手动巡检、注册表管理、阻塞式调度、Web 启动 |
| Agent 编排 | `agent/core.py` | LangGraph 状态图、ReAct 循环、HITL、路由、通知节点 |
| 决策提示词 | `agent/prompts.py` | LLM 的工具使用规则和输出约束 |
| 确定性工具 | `tools/` | 采集、基线、比较、告警、报告、评估、注册表 |
| 采集策略 | `collectors/` | GitHub、电商、Feed、JSON-LD、App Store 采集器 |
| 告警解释 | `explain/` | facts + inference，仅展示，不进入判定分支 |
| 持久化 | `storage/database.py` | SQLite 表、查询、摘要、迁移和线程锁 |
| 定时调度 | `scheduler/` | CLI/Web 共用触发器策略与巡检任务构造 |
| Web 管理台 | `webapp/` | FastAPI 页面、JSON API、后台任务、Web HITL、调度设置 |
| 对外 REST API | `api/` | `/v1` 路由、API Key 鉴权与限流、错误封套、SSE；只 import `service/` |
| 应用服务 | `service/` | run / 审批 / 产品 / 告警用例，`TaskRunner`、`PendingRegistry`、幂等与状态映射 |
| App Store 实时链路 | `appstore_live/` | 30 秒采集、5 分钟聚合、窗口查询和降采样 |
| 报告模板 | `templates/` | Jinja2 Markdown/HTML 报告 |
| 测试与 CI | `tests/`、`.github/workflows/ci.yml` | 离线回归、网络测试、Python 3.10/3.12 CI |

## Agent 图与关键边界

```text
START
  -> fetch_analyze
  -> explain
  -> route
       -> confirm (仅存在 critical 告警)
       -> notify
  -> report
  -> END
```

- `fetch_analyze` 内的 LLM 只能调用已注册工具；它负责采集、比较和创建告警，不能发送通知。
- `explain` 是 best-effort 节点，默认只使用本地证据；外部搜索 provider 默认关闭。解释失败不影响告警送达。
- 路由判断是确定性代码：`pending_alerts` 中只要有一条 `severity == critical`，就必须走 HITL。
- `notify` 节点直接调用仅内部可见的 `send_webhook_alert` / `send_console_alert`。
- 通知工具故意不注册到 `_build_tools()` 和 `_TOOL_FUNCTIONS`，防止 LLM 绕过 HITL。

## 一次巡检的数据流

```text
collect_*
  -> raw_data
  -> get_baseline / compare_metrics / compare_version_change
  -> create_alert (去重、升级、写 alerts)
  -> explain (展示用解释)
  -> route
  -> confirm (critical 时 interrupt)
  -> notify (直接调用 notifier，写 notification_logs)
  -> generate_report (写 data/reports/)
  -> eval_runs (success / collection_ok / latency / error_summary)
```

## 怎么跑

首次安装和配置：

```bash
pip install -r requirements.txt
# 根据 .env.example 配置 OPENAI_API_KEY；GitHub token 和 webhook 可选
```

手动巡检：

```bash
python main.py --repo "facebook/react" --check
python main.py --task "检查 facebook/react 和 P1001 的价格"   # --task 可单独使用
```

注册和定时巡检：

```bash
python main.py --register "github:facebook/react" github latest_version \
  --product-args '{"owner": "facebook", "repo": "react"}'
python main.py --list-products
python main.py --schedule
python main.py --schedule --interval-minutes 10 --start-now
```

Web 管理台：

```bash
python main.py --serve
```

默认地址是 `http://127.0.0.1:8000`。主要页面：`/` 概览、`/products` 产品、`/alerts` 告警与 HITL 决策卡、`/reports` 报告列表与预览、`/notifications` 通知审计、`/appstore` 实时评分。当前没有登录鉴权，不应绑定到公网地址。

对外 REST API（`/v1`，与上面的管理台是两个独立应用）：

```bash
# .env 里先设置 API_KEYS（逗号分隔多个）；默认开启鉴权，没配 key 时一律 401
uvicorn api.app:create_app --factory --port 8080
curl -H "X-API-Key: <key>" http://127.0.0.1:8080/v1/runs
```

容器化（单机单实例，数据落在宿主机 `./data`）：

```bash
docker compose up -d          # 起 API，8080 端口
curl http://127.0.0.1:8080/readyz
```

## 怎么验证

离线回归：

```bash
python -m pytest
```

网络测试：

```bash
python -m pytest -m network
python -m scripts.eval_alert_quality   # 告警质量基准（离线、可复跑）
```

改了 `/v1` 契约之后（快照测试会拦住静默漂移）：

```bash
python -m scripts.dump_openapi         # 重生成 tests/fixtures/openapi.json 并提交 diff
```

当前验证基线（2026-11-28，`pytest --collect-only` 实跑为准）：

```text
497 passed, 8 deselected, 1 warning
```

8 项网络测试被 `pytest.ini` 的默认 `-m "not network"` 排除。CI 也只运行非网络测试，
矩阵为 Python 3.11 和 3.12（scikit-learn 1.9.1 要求 >=3.11）。

在受限沙箱中，如果系统临时目录不可读，可用工作区内的 pytest basetemp 重跑：

```powershell
.\.venv\Scripts\python.exe -m pytest -q --basetemp=.pytest-tmp-codex
```

端到端验证仍应以一次真实巡检为准：

```bash
python main.py --repo "facebook/react" --check
```

该命令会访问外部 LLM/GitHub，critical 告警可能等待人工确认，并应在 `data/reports/`
生成报告。测试通过不等于真实 API、Webhook 和凭证配置已验证。

## 当前完成度

已实现：

- 核心 LangGraph 巡检闭环、HITL、通知门控、告警去重与升级。
- 6 个注册源和 19 个 LLM 可见工具，另有 2 个仅内部通知工具。
- Markdown/HTML 报告、运行评估、通知审计和告警解释。
- CLI 手动任务、产品注册表、每日/分钟间隔调度和 Web 调度设置。
- FastAPI Web 管理台、线程池巡检、Web HITL 队列和超时自动拒绝。
- App Store 实时评分采集、聚合、查询、降采样和独立页面。
- 497 项默认本地测试和 8 项网络测试；GitHub Actions CI（Python 3.11 / 3.12，含 coverage 门禁 / ruff / mypy advisory / 超时）。
- 采集落库不可被模型绕过：5 个写 raw_data 的采集工具不再在 schema 暴露 `store`，`ToolSpec.locked_args` 在 dispatch 时强制 `store=True`（本地小模型曾主动传 `store:false`，采集成功却不落库，基线永远为空）。LLM 超时与巡检并发按端点自适应：本地 300s / 串行，云端 60s / 4。
- 阶段 0：面试叙事改写为「缺陷 → 修复 → 回归测试 → 今天可验证」，并沉淀 [ADR 0001](adr/0001-notification-tools-invisible-to-llm.md)；测试会校验叙事引用的代码符号与测试名真实存在。
- 阶段 0：仓库可展示 —— CI badge、矢量架构图、MIT LICENSE、依赖精确锁版本（含 pytest）、Python 3.11+ 要求。
- 阶段 0：演示路径断点清零 —— `--task` 单用、`--register` 报错示例可照抄、`.env.example` 默认值与 `config.py` 对齐、viewport 生效、报告模板无 `None` 且状态三态配色、产品详情图表作用域与 resize 监听修复；每项均有回归测试（`tests/test_stage0_consistency.py`）。
- 阶段 1 · P1-1：`reports` 表 + 稳定 `report_id`（同秒并发不覆盖）+ `/api/reports` + `/reports` 列表与预览页 + 「本次 vs 上次」差异视图；HTML 预览走 `sandbox=""` iframe 与 CSP；历史产物首次访问时幂等回填。
- 阶段 1 · P1-2：`hitl_pending` + `alert_decisions` 两张表；pending 重启后按 `thread_id` 从 checkpoint 恢复；决策卡含倒计时 / 影响面 / 超时后果 / 按告警粒度选择与内联状态更新；approve / reject / 超时均落库留痕；**拒 critical 不再连坐同批 warning**。
- 阶段 1 · P1-6：设计 token、`:focus-visible`、微动效、统一 toast / loading / 空态、请求超时与竞态保护；全部内联 `onclick` 改为 `data-action` 事件委托，产品 ID 经 `dataset` 传递（消除上下文转义 XSS 面）。
- 阶段 2 · P1-3：每次巡检一个 ULID 风格 `run_id` + 独立 checkpoint 线程（不再用 `md5(任务文本)`）；`agent_runs` 表记录 created/running/paused/approved/rejected/done/failed；MAX_STEPS 耗尽不再吞掉告警（notify/report 仍执行并标 failed）；`pending_args` 按 `tool_call_id` 配对。
- 阶段 2 · P1-4：`tools/tool_registry.py` 单一能力边界注册表，声明 schema / handler / `side_effect_level`(read|write|notify) / `llm_visible`；notify 类被结构性设为不可见，write 类默认走 HITL 门控，外部采集结果打 `_untrusted` 数据隔离标记，异常统一记日志；`_TOOL_FUNCTIONS` 保留为注册表派生的兼容层。
- 阶段 2 · P1-5：去重与升级改为 DB 单事务（`create_alert_atomic`），升级只通知一次；负价 / 缺失 / 极端跳变在入库前被拒并写 `data_quality`；`compare_metrics` 不再输出 `Infinity`；`get_baseline(mode="ewma")` 作为可选灰度（均值仍是默认且语义不变）；`python -m scripts.eval_alert_quality` 可复跑 golden set。
- 阶段 2 · P2-1：`/healthz` + `/api/runs` + `agent_runs` 真实指标（run_id / tool_calls / prompt & completion tokens / 延迟），结构化日志，消除 `tool_calls=0` 硬编码。
- 阶段 2 · P2-2：`schema_version` 版本化迁移（旧库无损升级）、WAL + busy_timeout、复合索引 + 批量查询消 N+1、`query_raw(limit=)` 点数上限、基线上下文截断、`cleanup_raw_data()` TTL。
- 阶段 2 · P2-3：`scheduler_runs` 执行/错过/补跑记录、显式 `job_defaults`、每个 job 独立 trigger、CLI/Web 共用 `SCHEDULE_HITL_POLICY`、调度路径 `eval_runs.product_id` 落值。
- 阶段 3 · P2-4：出站 URL 拒绝私网/回环/元数据 IP 与内嵌凭据、禁重定向、2 MiB 响应上限、可选主机 allowlist；`scripts/price_server.py` 默认只绑 127.0.0.1；`webapp/security.py` 提供可选 token 鉴权 + CSRF 双提交 + 限流（默认关闭）；`/api/products` 的 `args` 校验拒绝私网 URL。
- 阶段 3 · P2-5：`tests/test_notifier.py` 去掉自证式签名断言（改走真实 `_signed_post_feishu` + 可复用 `assert_sign_is_url_encoded`），新增变异测试与「每次重试刷新签名」回归；新增 `tests/test_github_collector_offline.py`（7 项，零网络）；`pytest.ini` 加 `--strict-markers`；CI 加 `--cov-fail-under=40` / ruff 阻断 / mypy advisory / `--timeout=60`。
- 阶段 3 · P2-6：`config.py` 校验层（`ConfigError` 带字段名）、删除死配置、补齐 [ADR 0002](adr/0002-llm-never-does-math.md) 与 [ADR 0003](adr/0003-single-writer-sqlite.md)（连 ADR 0001 共 3 篇）、README Mermaid 架构图、清理文档中的个人绝对路径；README 相对链接全部可解析。
- 阶段 4 · API 服务化：新增 `api/`（传输层，只 import `service/`，由 `test_api_layer_boundary.py` 扫描守住）与 `service/`（run / 审批 / 产品 / 告警用例）；`/v1/runs` 异步提交（202 + `Location`）、查询/列表/取消、降级 SSE；`/v1/approvals` 用 HTTP 决策（`decided_by='api'`）；`/v1/products`、`/v1/alerts`；`Idempotency-Key` 幂等（同 key 并发只产生 1 个 run）；`agent_runs` 加 `source` / `cancel_requested_at` / `idempotency_key` 与 `api_idempotency` 表（迁移 v3，只加列）；API Key 鉴权默认开启 + 限流；`Dockerfile` + `docker-compose.yml`；OpenAPI 快照测试；`webapp/api.py` 改调 `service/`，`webapp/hitl.py` 降为兼容壳。

当前限制：

- Web 鉴权 / CSRF / 限流已实现但**默认关闭**（单机演示零配置可跑）；只应绑定 `127.0.0.1`，需要暴露到受信任网络时必须设 `WEB_AUTH_ENABLED=1` + `WEB_AUTH_TOKEN`。出站 DNS 解析校验默认关闭（离线可跑），极端 DNS rebinding 场景需显式开启 `OUTBOUND_RESOLVE_DNS=1`。
- 外部搜索 provider 默认关闭；告警解释主要依赖本地证据。
- 有 `Dockerfile` + `docker-compose.yml`（单机单实例，数据挂载 `./data`），但没有生产编排（K8s）、集中式日志或分布式任务队列。
- `/v1` 的 SSE 是**降级实现**：只推 `status` / `hitl` / `done` / `error`，没有 `tool_call` 级事件（现有图用 `graph.invoke` 跑完整图，拿不到 LangGraph 的 custom stream）；需要工具调用细节的客户端轮询 `GET /v1/runs/{id}`。
- `/v1/runs/{id}/report` 与 `/alerts` 未实现：`reports` / `alerts` 表都没有 `run_id` 列，按 run 精确取数要迁移 v4；`RunOut._links` 的这两个字段返回 `null`，不给必然 404 的假链接。
- run 没有租约/心跳：进程被 kill 时正在执行的 run 会停在 `running`，不会自动收敛；重启只重排 `created`（排队）状态且从未启动过的作业。
- Web 管理台与 `/v1` 是两个进程、各自持有 `PendingRegistry`：审批 token 只能由持有它的进程决策（异地决策返回 404 并说明原因），这是刻意的防重复 resume 设计。
- pending HITL 已可跨重启恢复（按 `hitl_pending.thread_id` 找回 run_id 派生的 checkpoint）；若 checkpoint 已被清理，恢复项会在超时后自动拒绝并留痕。
- 能力边界注册表仍是「注册表 + 兼容层」渐进迁移：`_TOOL_FUNCTIONS` 由注册表派生，Collector 子类本身仍需在 `collectors/base.py` 注册；新增数据源的收敛点是 `tools/tool_registry.py::_handler_map()` + 所属模块的 `TOOL_SPECS`，尚未做到严格「只改一处」。
- EWMA 基线是可选 `mode`，默认仍是包含本次观测的均值；评测集只有 8 个手工标注样本，不能当作生产级精度结论。
- 调度 HITL 策略已统一到 `SCHEDULE_HITL_POLICY`，但 Web 手动触发的巡检仍固定走人工队列（符合交互预期）；MemoryJobStore 的 job 定义本身仍不跨重启持久化（执行记录已落库）。
- 本地单卡模型必须串行巡检（`CHECK_MAX_WORKERS=1`，已是本地端点默认值）：4 路并发会在 GPU 上排队，把单次调用拖过超时线（2026-11-28 实测 3 条 run 全部 `Request timed out.`）。云端 API 可放宽到 4。
- GitHub 采集依赖有效 token：`.env` 的 `GITHUB_TOKEN` 失效时接口返回 401，匿名可用但只有 60 次/小时。
- 默认测试不会访问真实 LLM、GitHub、Feed、Sitemap、JSON-LD 或 webhook。
- 真实 UI 截图 / 90 秒演示 GIF 仍未产出（方案阶段 1 的演示产出，不属于「四、优化项」的逐项可验证效果）；README 首屏改用可版本控制的 SVG 架构图 + Mermaid 图。`data/reports/` 中 65 份历史报告仍含 `- 巡检范围: None`，模板已修复但历史产物未改写。
- 前端脚本仍是原生全局脚本 + 事件委托，**未做 ES module 化**（`appstore.js` 依赖全局 UMD echarts，大爆炸改写风险高于收益；内联 onclick 已清零）。
- 覆盖率与 mypy：pytest-cov / pytest-timeout / ruff / mypy 只在 CI 安装，本地 `.venv` 未装，故本地无覆盖率数据；mypy 步骤为 advisory（项目无全量类型标注基线），ruff 与 coverage 门禁为阻断。
- 仓库卫生：`AGENTS.md`、`docs/project-overview.md` 与分阶段改造的新文件已入库；41 个 `.claude` 缓存文件仍被跟踪（`.gitignore` 已忽略该目录，但已跟踪的记录要 `git rm --cached` 才会脱离，属独立操作）。两条历史 commit message 是 `git status` 输出。历史改写（含 `git rm --cached`）须先取得用户确认。

## 文档维护规则

- 新会话先读本文件；实现细节进入 README、`AGENTS.md` 和 `docs/workflow.md`。
- 架构、命令、工具数量、测试数量或完成度变化时，同步更新本文件。
- 不要在 CLAUDE.md 等入口中复制大段易漂移状态；入口文件应指向本文件。
- “未实现”“规划中”“预留”只能写成真实状态，不能把已实现功能继续标为占位。
