# 🤖 Competitor Monitor Agent

[![CI](https://github.com/nishuoyang/competitor-monitor/actions/workflows/ci.yml/badge.svg)](https://github.com/nishuoyang/competitor-monitor/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![pytest](https://img.shields.io/badge/tests-pytest-blue.svg)](https://docs.pytest.org/)

**多源竞品监控与异常告警 Agent** —— 让 LLM 当分析师，让代码当计算器。

> 设计哲学：**LLM 只做决策和编排，所有精确计算和数据操作由确定性代码执行。**
> 它会思考"该查什么、该比什么、该不该告警"，但永远不会自己算数学。

![架构与能力边界](docs/assets/architecture.svg)

> 新会话或项目新人先读 [docs/project-overview.md](docs/project-overview.md)，
> 其中包含当前架构、运行方式、验证基线、完成度和已知限制。
> 面试叙事与逐条可验证定位见 [docs/interview-talk.md](docs/interview-talk.md)，
> 关键取舍见 [docs/adr/](docs/adr/0001-notification-tools-invisible-to-llm.md)。

---

## 🧭 它是什么

一个自主巡检机器人。每天盯住你的竞品：

- 📦 **GitHub Release** — 对手发了什么新版本、几时发的、发了什么
- 💰 **电商价格** — 竞品 SKU 有没有偷偷调价
- 🧾 **商品 Feed / JSON-LD** — 官方目录、商品详情页结构化价格
- 🗺️ **Sitemap** — 发现商品详情页 URL，再进入结构化解析
- ⭐ **App Store 评分** — 用户口碑有没有崩

发现异常 → 走人类确认 → 推送飞书/钉钉 → 留下结构化报告 → 记入成功率评估。

## 🎬 一分钟体验

需要 **Python 3.11+**。依赖已锁定精确版本（含 pytest），干净 clone 三步即可验证：

```bash
# 若尚无虚拟环境：`python -m venv .venv` 并激活（Windows: .venv\Scripts\activate）
pip install -r requirements.txt
python -m pytest                                 # 全绿，零网络
python main.py --serve                           # http://127.0.0.1:8000 出页面
cp .env.example .env                             # 填 OPENAI_API_KEY 后跑真实巡检
python main.py --repo "facebook/react" --check
```

你会看到 agent 自主完成：**采集 → 基线对比 → 异常判定 → (critical 时暂停问你) → 推送 → 报告**。

```
============================================================
[HITL] 1 条 Critical 告警待确认
  --- 告警 1 ---
  product: ecommerce:P1001
  detail : SKU P1001 当前价格 55.83，30 天基线 90.66，下跌 38.42%
  alert  : #42
============================================================
发送该告警通知？(approve/reject) [reject]:
```

## 🏗️ 架构

```
┌─────────────────────────────────────────────────────────────┐
│                        agent/ (langgraph 图)                │
│                                                             │
│   fetch_analyze ─► explain ─► 路由 ─► confirm ──► notify     │
│      (LLM ReAct        │   ↑ 人类决定 (interrupt!)      │   │
│       采集+建告警)      │       └ approve/reject         │   │
│      ⚠️ 看不到通知工具  │                                  │   │
│                        └─► notify ◄─ warning/info 直通   │   │
│                                              │            │
└──────────────┬──────────────────────────────┼────────────┘
               │                              │
    ┌──────────▼──────────┐        ┌──────────▼──────────┐
    │   tools/ (确定性)    │        │  collectors/ (策略)  │
    │  collect / baseline │        │  github / ecommerce │
    │  alert / report     │        │  feed / jsonld      │
    │  eval / registry    │        │  sitemap / appstore │
    │  notifier (仅内部)  │        └──────────┬──────────┘
    │                     │                   │ tenacity 重试×3
    └──────────┬──────────┘                   │    签名每次重试刷新
               │                              │
    ┌──────────▼──────────────────────────────▼──────────┐
    │               storage/ SQLite (WAL)                │
    │   raw_data → baselines → alerts → eval_runs        │
    │   monitored_products → notification_logs (审计)    │
    └────────────────────────────────────────────────────┘
```

### 能力边界与数据流（Mermaid）

```mermaid
flowchart LR
  U[注册产品 / 定时触发] --> FA[fetch_analyze<br/>LLM 只做编排]
  FA --> EX[explain<br/>facts + inference]
  EX --> R{route<br/>确定性: 有 critical?}
  R -->|是| C[confirm<br/>interrupt 暂停 HITL]
  R -->|否| N[notify]
  C -->|approve / 按告警粒度| N
  C -->|reject| N
  N --> REP[report<br/>reports 表 + /reports 预览]
  FA -.可见工具仅 19 个.-> TR[ToolRegistry]
  TR -.notify 结构性不可见.-> NOT[notifier<br/>仅内部直调]
  N --> NOT
  TR --> DB[(SQLite WAL<br/>18 张表)]
  REP --> DB
  NOT --> DB
```

## 🔄 数据流（一次巡检的旅程）

```
1. 采集     collect_latest_release("facebook/react")
            ──►  {"product_id": "github:facebook/react",
            │     "metric": "latest_version",
            │     "value": "v19.2.8", "collected_at": ...}
            ──► 存入 raw_data
2. 基线     get_baseline(pid, metric, days) ──► 历史均值（缓存进 baselines）
3. 对比     compare_metrics(current, baseline, 0.1)
            │  纯代码精确比较 —— LLM 永不碰数学
            ▼ 偏差 > 10% ?
4. 告警     create_alert(...)     ← 24h 同类型自动去重；warning 重复自动升 critical
5. 门控     any(severity == critical) ? ──► 暂停，问人类（支持多条同时确认）
6. 推送     send_webhook_alert   ← 飞书/钉钉，富文本卡片，HMAC 加签（签名每次重试刷新）
7. 审计     notification_logs    ← 每次发送成功/失败落库，可查成功率
8. 报告     generate_report      ← Jinja2 渲染，落盘 data/reports/
9. 复盘     eval_runs 记录       ← 成功率 / 延迟自动统计
```

**告警原因说明**：图结构现在是
`fetch_analyze → explain → route → confirm/notify → report`。`explain` 只处理会被推送
的告警，证据来自 GitHub release notes 与 App Store 最新差评原文；外部搜索默认关闭，
provider 注册在 `explain/search.py`。解释生成失败会降级为无解释，不影响告警送达；
解释调用不挂任何 tools，输出只用于展示并随 HITL 与通知一起呈现。

## 🎯 设计亮点

| 设计 | 为什么 |
| --- | --- |
| **LLM 不做数学** | `compare_metrics` 是唯一数值比较入口。幻觉算错价格的告警是零容忍事故 |
| **LLM 看不到通知工具** | 最小权限原则：通知工具从 LLM 的 tools 列表移除，由流水线节点直接调用 Python 函数。LLM **不可能**绕过 HITL 门控 |
| **策略模式采集器** | 新增数据源 = 继承 `Collector` + 注册一行。统一 `{"product_id", "metric", "value", "collected_at"}` |
| **HITL 门控在图上** | `interrupt()` 是**确定性暂停点**——"该不该问人"由 severity 决定，不由 LLM 心情 |
| **升级 severity 同步** | `create_alert` 返回 `current_severity`，路由节点看到 DB 真实级别（不会因升级漏掉 HITL） |
| **多条告警支持** | `pending_alerts` 列表收集所有告警，路由检查每一条是否有 critical |
| **checkpoint 持久化** | SqliteSaver + WAL，进程崩了 resume 继续，不丢上下文 |
| **告警自动去重+升级** | 同 product+type 24h 内去重；warning 重复自动升 critical 并**重新通知** |
| **通知审计日志** | `notification_logs` 表记录每次发送成功/失败，可查历史、统计成功率 |
| **双通道统计异常** | 阈值比较（`compare_metrics`）抓"幅度"，Isolation Forest（`detect_outliers`）抓"形状" |
| **签名重试安全** | 飞书/钉钉签名在每次重试时重新生成，防止指数退避导致签名过期 |
| **自我评估** | 每次运行自动落 `eval_runs`——成功率不靠 LLM 自评，靠客观完成信号 |
| **采集结果单独计口径** | `success` 只表示流程未崩；`collection_ok` 单独记录"这次巡检是否真取到数据"，避免采集失败被算成成功、成功率虚高 |
| **工具 docstring = 工具描述** | 注释即 Function Calling description，一处维护 |
| **报告接回产品（P1-1）** | 产物不可见等于没做：稳定 ID + DB 索引 + `/reports` 列表与预览 + 本次/上次差异；HTML 预览用 `sandbox=""` iframe + CSP 隔离 |
| **HITL 可恢复可审计（P1-2）** | pending 落库 + `thread_id` 恢复 checkpoint；决策卡显示倒计时/影响面/超时后果，按告警粒度审批；**拒 critical 不连坐同批 warning** |
| **上下文相关转义（P1-6）** | 内联 `onclick` 全部改为 `data-action` 事件委托，产品 ID 走 `dataset`；HTML 转义与 JS 字符串转义不再混用 |
| **能力边界注册表（P1-4）** | name / schema / handler / `side_effect_level` / `llm_visible` 一处声明；notify 结构性不可见、write 默认走 HITL、外部数据打隔离标记 —— **把隐性约定变成显式模型** |
| **run 幂等（P1-3）** | 每次巡检独立 `run_id` + 独立 checkpoint；超步不再吞告警，状态可查可重放 |
| **告警可信（P1-5）** | 去重单事务、升级只通知一次、坏数据入库前留痕拒收；EWMA 可选灰度，均值语义不动 |
| **可观测与数据层（P2-1/2-2）** | 真实 tool_calls / token / 延迟 + `/healthz`；版本化迁移、WAL、批量查询消 N+1、点数上限与 TTL |
| **调度可运维（P2-3）** | 显式 job_defaults、独立 trigger、错过触发留痕与补跑、CLI/Web 共用 HITL 策略 |

## 🚀 使用

```bash
# 手动巡检
python main.py --repo "facebook/react" --check
python main.py --task "检查 facebook/react 和 P1001 的价格"   # --task 可单独使用

# critical 告警确认超时（默认 120s，0=无限等）
python main.py --repo "facebook/react" --check --approval-timeout 60

# 定时巡检（APScheduler）—— 基于产品注册表
# 先注册要监控的产品
# source: github / ecommerce_demo / ecommerce_http / ecommerce_feed /
#         ecommerce_jsonld / appstore
python main.py --register "github:facebook/react" github latest_version --product-args '{"owner": "facebook", "repo": "react"}'
python main.py --register "ecommerce:P1001" ecommerce_demo price
python main.py --register "ecommerce:P1001" ecommerce_feed price --product-args '{"sku": "P1001", "feed_url": "https://shop.example/feed.csv"}'
python main.py --register "ecommerce:P1001" ecommerce_jsonld price --product-args '{"url": "https://shop.example/p/1001", "sku": "P1001"}'

# 查看 / 暂停监控
python main.py --list-products
python main.py --unregister "github:facebook/react"

# 启动定时巡检（遍历所有 active 产品，Ctrl+C 停止）
python main.py --schedule
python main.py --schedule --schedule-now   # 启动先跑一轮

# 从当前时间起每 10 分钟巡检一次
python main.py --schedule --interval-minutes 10 --start-now

# 从每天 09:00 起每小时巡检一次
python main.py --schedule --interval-minutes 60 --start-at 09:00

# Web 管理台（本地 127.0.0.1:8000）：看板/产品/告警/报告/通知/App Store + 浏览器内 HITL 确认
python main.py --serve
```

**配置**（`.env`）：`OPENAI_API_KEY` 必填；`GITHUB_TOKEN` 建议（匿名 60 次/h）；`FLYBOOK_WEBHOOK_URL/SECRET`、`DINGTALK_WEBHOOK_URL/SECRET` 可选；`THRESHOLD_RATIO` 默认 0.1；`SCHEDULE_HOUR/MINUTE` 为定时锚点，`SCHEDULE_INTERVAL_MINUTES` 为 0 时保持每日一次，大于 0 时按 N 分钟循环。非法数值会报出字段名（如 `配置项 SCHEDULE_HOUR 必须是整数`），不会裸崩。

**安全默认值（P2-4）**：出站采集拒绝私网 / 回环 / 元数据 IP、禁重定向、2 MiB 响应上限；mock 价格服务默认只绑 `127.0.0.1`。Web 鉴权 / CSRF / 限流默认关闭以便本地演示，需要暴露到受信任网络时设 `WEB_AUTH_ENABLED=1`、`WEB_AUTH_TOKEN`、`WEB_CSRF_ENABLED=1`。

**决策记录（ADR）**：[0001 · 通知工具对 LLM 不可见](docs/adr/0001-notification-tools-invisible-to-llm.md) · [0002 · LLM 不做数学与判定](docs/adr/0002-llm-never-does-math.md) · [0003 · SQLite 单写边界](docs/adr/0003-single-writer-sqlite.md)

Web 管理台概览页的「定时巡检」面板可直接切换每日/间隔并保存；保存后写入 `scheduler_settings` 表并立即重建 Web 调度任务，`--serve` 启动时优先读取该表，CLI `--schedule` 不受影响。

`/healthz` 返回 DB/schema 版本、调度器状态与最近一次 run 的成本指标（run_id / tool_calls / tokens / 延迟），`/api/runs` 列出历史 run。

`/reports` 页面列出每次巡检生成的 Markdown / HTML 报告（稳定 `report_id` + 生成时间），点击一行可在 `sandbox=""` iframe 中隔离预览，并查看相对上一次报告的新增 / 已消失告警与检查项变化。历史 `data/reports/` 产物在首次打开该页时幂等回填到 `reports` 表。HITL 决策卡在 `/` 与 `/alerts` 展示倒计时、影响面与超时后果，支持按告警粒度选择后一次性提交，全过程写入 `alert_decisions`。

## ⭐ App Store 实时评分

Web 管理台提供独立的 `/appstore` 页面，与 Agent 巡检链路分开运行：

- 独立 App Store 应用清单；每个 active 应用由 Web 后台每 30 秒采集一次评分。
- 原始 30 秒样本保留 24 小时，5 分钟聚合数据保留 30 天。
- 页面每 10 秒轮询确定性 overview API；每个应用使用独立折线图，支持 `1h / 6h / 24h / 7d`，每个窗口最多返回 300 个点。
- 可用数字 App ID 或 App Store 链接添加应用，并选择国家/地区 storefront。
- 「加入注册表」是可选操作，会同步到 `monitored_products`；实时采集本身不依赖注册表。
- 从实时清单「移除」是软删除：停止该应用的 30 秒任务并保留历史，不会移除 `monitored_products` 中的注册项。
- 采集、聚合、查询、降采样和页面展示都不调用 Agent、LLM、prompt 或 Function Calling。

## 🧪 测试

```bash
python -m pytest              # 346 项本地测试通过，另 8 项网络测试默认跳过
python -m pytest -m network   # 真实 API / Feed / Sitemap / JSON-LD
python -m scripts.eval_alert_quality   # 告警质量基准：均值 vs EWMA 的 precision/recall/误报率
```

网络测试默认跳过；HITL 用脚本化 fake LLM 跑**真实 langgraph 图**，零 API 成本。
当前状态与验证基线见 [docs/project-overview.md](docs/project-overview.md)。

> **当前完成度（2026-11-09）**：优化方案「四、优化项」P0-1~3、P1-1~6、P2-1~6 共 15 项已按阶段 0→3 全部交付；
> 19 个 LLM 可见工具 + 2 个仅内部通知工具；346 项本地测试 + 8 项网络测试。
> 工具数量由 `tests/test_stage0_consistency.py::test_notifier_tools_are_invisible_in_real_code`
> 锁定，新增工具需同步更新本文件、`AGENTS.md` 与 `CLAUDE.md`。

## 🗂️ 工具清单（19 个 LLM 可见 + 2 个仅内部）

| 类别 | 工具 | LLM 可见 |
| --- | --- | --- |
| 采集 | `collect_latest_release` / `collect_product_price` / `collect_feed_price` / `collect_jsonld_price` / `discover_sitemap_urls` / `collect_appstore_rating` | ✅ |
| 分析 | `get_baseline` / `compare_metrics` / `get_statistics` / `detect_outliers` / `predict_trend` | ✅ |
| 告警 | `create_alert` / `check_duplicate_alert` | ✅ |
| 通知 | `send_console_alert` / `send_webhook_alert` | ❌ 仅内部 |
| 报告 | `generate_report`（支持 `format=md/html`） | ✅ |
| 评估 | `eval_summary` | ✅ |
| 注册表 | `register_product` / `list_products` / `unregister_product` | ✅ |

> ⚠️ 通知工具（`send_console_alert` / `send_webhook_alert`）**故意不注册到 LLM 的 tools 列表**。LLM 看不到它们，所以不可能绕过 HITL 门控自行发通知。通知由 `_notify()` 节点直接调用 Python 函数完成。
>
> `explain` 节点生成解释时也不挂任何 tools；解释输出只用于展示，不进入任何判定分支。

## 🗄️ 数据（SQLite，`data/monitor.db`）

| 表 | 存什么 |
| --- | --- |
| `raw_data` | 每次采集的原始观测（JSON value） |
| `baselines` | 计算好的基线缓存（按 window_days） |
| `alerts` | 告警（24h 去重键：product_id + alert_type；warning 重复自动升 critical；返回 `current_severity` 同步路由） |
| `eval_runs` | 每次运行的产品、成败/延迟、采集结果（`collection_ok`）与错误摘要（成功率统计） |
| `monitored_products` | 注册表：调度器监控哪些产品（source/args/metric） |
| `notification_logs` | 通知审计：每次发送的 channel/success/error/message（可查成功率） |
| `scheduler_settings` | Web 管理台保存的每日/间隔调度配置 |
| `appstore_apps` | App Store 实时评分独立清单和最近采集状态 |
| `appstore_rating_samples` | 30 秒原始评分样本（保留 24 小时） |
| `appstore_rating_rollups` | 5 分钟评分聚合桶（保留 30 天） |
| `alert_explanations` | 告警 facts/inference/sources；仅用于展示，不参与判定 |
| `reports` | 报告索引：稳定 `report_id` / 路径 / 摘要 / 检查与告警 JSON；同秒并发不覆盖（P1-1） |
| `hitl_pending` | 待确认运行：token / `thread_id` / deadline / status，供进程重启恢复（P1-2） |
| `alert_decisions` | 决策审计：按告警 approve/reject + 审批人 + 时间 + 原因，含超时自动拒绝（P1-2） |
| `schema_version` | 版本化迁移游标，旧库无损升级（P2-2） |
| `agent_runs` | run 状态机 + 真实成本指标：run_id / thread_id / tool_calls / tokens / 延迟 / 超步标记（P1-3、P2-1） |
| `data_quality` | 被拒观测留痕：负价、缺失、极端跳变（P1-5） |
| `scheduler_runs` | 调度执行 / 错过触发 / 补跑记录（P2-3） |

## 🧭 项目结构

```
competitor-monitor/
├── main.py                  # 入口：手动 / 定时 / Web
├── webapp/                  # Web 管理台（FastAPI 页面 + /api JSON + HITL + App Store 调度）
├── appstore_live/           # 实时评分服务（解析、采集编排、降采样、注册表同步）
├── config.py                # 集中配置（环境变量 + 默认值）
├── agent/                   # langgraph 图 + prompt
│   ├── core.py              # Agent 类、HITL 门控、图节点、工具注册
│   └── prompts.py           # 系统提示词（ReAct + 工具说明 + 输出格式）
├── tools/                   # 19 个 LLM 可见 + 2 个仅内部工具
│   ├── helpers.py           # 共享 DB 单例
│   ├── collector.py         # API / Demo 采集工具
│   ├── product_web.py       # Feed / JSON-LD / Sitemap 工具
│   ├── baseline.py          # 基线/比较/统计/离群/趋势
│   ├── alert.py             # 告警创建+去重+升级
│   ├── notifier.py          # 通知（仅内部，飞书/钉钉/console）
│   ├── report.py            # Jinja2 报告渲染
│   ├── eval.py              # 评估统计
│   ├── registry.py          # 产品注册表
│   ├── tool_registry.py     # 能力边界注册表（P1-4）
│   ├── run_context.py       # run_id + 独立 thread_id（P1-3）
│   └── data_quality.py      # 采集观测质量闸门（P1-5）
├── collectors/              # GitHub / 电商 / Feed / JSON-LD / Sitemap / App Store
├── storage/                 # SQLite 封装（18 张表，含 schema_version 版本化迁移）
├── scheduler/               # APScheduler
├── templates/               # Jinja2 报告模板（md + html）
├── tests/                   # pytest（354 项：346 项本地 + 8 项网络测试）
└── .github/workflows/       # GitHub Actions CI
```

## 📌 已知注意点

- **Steam++ 加速器会劫持 HTTPS**（Windows）→ `CERTIFICATE_VERIFY_FAILED`，退出即可。禁止 `verify=False` 绕过（泄露 token）
- **飞书 19021 的根因是 sign 未 URL 编码**：base64 签名含 `+` `/` `=`，必须 `quote(sign, safe='')`（已修）
- **飞书签名必须每次重试刷新**：tenacity 指数退避最大 10s，旧签名可能过期（已修：`_signed_post_feishu` 在重试循环内生成签名）
- GitHub 匿名 API 60 次/小时，建议配 token
- Windows 控制台中文乱码是 GBK 显示问题，日志文件（UTF-8）正常

---

*由 LLM 决策、由代码计算、由人类把关。*
