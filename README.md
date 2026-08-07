# 🤖 Competitor Monitor Agent

**多源竞品监控与异常告警 Agent** —— 让 LLM 当分析师，让代码当计算器。

> 设计哲学：**LLM 只做决策和编排，所有精确计算和数据操作由确定性代码执行。**
> 它会思考"该查什么、该比什么、该不该告警"，但永远不会自己算数学。

---

## 🧭 它是什么

一个自主巡检机器人。每天盯住你的竞品：

- 📦 **GitHub Release** — 对手发了什么新版本、几时发的、发了什么
- 💰 **电商价格** — 竞品 SKU 有没有偷偷调价
- ⭐ **App Store 评分** — 用户口碑有没有崩

发现异常 → 走人类确认 → 推送飞书/钉钉 → 留下结构化报告 → 记入成功率评估。

## 🎬 一分钟体验

```bash
pip install -r requirements.txt && cp .env.example .env   # 填 OPENAI_API_KEY

python main.py --repo "facebook/react" --check
```

你会看到 agent 自主完成：**采集 → 基线对比 → 异常判定 → (critical 时暂停问你) → 推送 → 报告**。

```
------------------------------------------------------------
[HITL] Critical 告警待确认
  product: ecommerce:P1001
  detail : SKU P1001 当前价格 55.83，30 天基线 90.66，下跌 38.42%
------------------------------------------------------------
发送该告警通知？(approve/reject) [reject]:
```

## 🏗️ 架构

```
┌─────────────────────────────────────────────────────────────┐
│                        agent/ (langgraph 图)                │
│                                                             │
│   fetch_analyze ──► 路由 ──► confirm (interrupt!) ──► notify │
│      (LLM ReAct        │       ↑ 人类决定                │   │
│       采集+建告警)      │       └ approve/reject         │   │
│                        └─► notify ◄─ warning/info 直通   │   │
│                                              │            │
└──────────────┬──────────────────────────────┼────────────┘
               │                              │
    ┌──────────▼──────────┐        ┌──────────▼──────────┐
    │   tools/ (确定性)    │        │  collectors/ (策略)  │
    │  collect / baseline │        │  github / ecommerce │
    │  alert / notifier   │        │  appstore / demo    │
    │  report / eval      │        └──────────┬──────────┘
    └──────────┬──────────┘                   │ tenacity 重试×3
               │                              │
    ┌──────────▼──────────────────────────────▼──────────┐
    │               storage/ SQLite (WAL)                │
    │   raw_data → baselines → alerts → eval_runs        │
    └────────────────────────────────────────────────────┘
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
4. 告警     create_alert(...)     ← 24h 同类型自动去重
5. 门控     severity == critical ? ──► 暂停，问人类
6. 推送     send_webhook_alert   ← 飞书/钉钉，HMAC 加签
7. 报告     generate_report      ← Jinja2 渲染，落盘 data/reports/
8. 复盘     eval_runs 记录       ← 成功率 / 延迟自动统计
```

## 🎯 设计亮点

| 设计 | 为什么 |
| --- | --- |
| **LLM 不做数学** | `compare_metrics` 是唯一数值比较入口。幻觉算错价格的告警是零容忍事故 |
| **策略模式采集器** | 新增数据源 = 继承 `Collector` + 注册一行。统一 `{"product_id", "metric", "value", "collected_at"}` |
| **HITL 门控在图上** | `interrupt()` 是**确定性暂停点**——"该不该问人"由 severity 决定，不由 LLM 心情 |
| **checkpoint 持久化** | SqliteSaver + WAL，进程崩了 resume 继续，不丢上下文 |
| **告警自动去重** | 同 product+type 24h 内只发一次，不会半夜轰炸 |
| **双通道统计异常** | 阈值比较（`compare_metrics`）抓"幅度"，Isolation Forest（`detect_outliers`）抓"形状" |
| **自我评估** | 每次运行自动落 `eval_runs`——成功率不靠 LLM 自评，靠客观完成信号 |
| **工具 docstring = 工具描述** | 注释即 Function Calling description，一处维护 |

## 🚀 使用

```bash
# 手动巡检
python main.py --repo "facebook/react" --check
python main.py --task "检查 facebook/react 和 P1001 的价格" --check

# critical 告警确认超时（默认 120s，0=无限等）
python main.py --repo "facebook/react" --check --approval-timeout 60

# 定时巡检（APScheduler）—— 基于产品注册表
# 先注册要监控的产品（source: github / ecommerce_demo / ecommerce_http / appstore）
python main.py --register "github:facebook/react" github latest_version --product-args '{"owner": "facebook", "repo": "react"}'
python main.py --register "ecommerce:P1001" ecommerce_demo price

# 查看 / 暂停监控
python main.py --list-products
python main.py --unregister "github:facebook/react"

# 启动每日巡检（遍历所有 active 产品，Ctrl+C 停止）
python main.py --schedule
python main.py --schedule --schedule-now   # 启动先跑一轮
```

**配置**（`.env`）：`OPENAI_API_KEY` 必填；`GITHUB_TOKEN` 建议（匿名 60 次/h）；`FLYBOOK_WEBHOOK_URL/SECRET`、`DINGTALK_WEBHOOK_URL/SECRET` 可选；`THRESHOLD_RATIO` 默认 0.1；`SCHEDULE_HOUR/MINUTE` 定时时间。

## 🧪 测试

```bash
python -m pytest              # 64 项本地测试（临时 DB 隔离，~7s）
python -m pytest -m network   # +2 项真实 API（GitHub / iTunes）
```

网络测试默认跳过；HITL 用脚本化 fake LLM 跑**真实 langgraph 图**，零 API 成本。

## 🗂️ 工具清单（17 个）

| 类别 | 工具 |
| --- | --- |
| 采集 | `collect_latest_release` / `collect_product_price` / `collect_appstore_rating` |
| 分析 | `get_baseline` / `compare_metrics` / `get_statistics` / `detect_outliers` / `predict_trend` |
| 告警 | `create_alert` / `check_duplicate_alert` |
| 通知 | `send_console_alert` / `send_webhook_alert` |
| 报告 | `generate_report`（支持 `format=md/html`） |
| 评估 | `eval_summary` |
| 注册表 | `register_product` / `list_products` / `unregister_product` |

## 🗄️ 数据（SQLite，`data/monitor.db`）

| 表 | 存什么 |
| --- | --- |
| `raw_data` | 每次采集的原始观测（JSON value） |
| `baselines` | 计算好的基线缓存（按 window_days） |
| `alerts` | 告警（24h 去重键：product_id + alert_type；warning 重复自动升 critical） |
| `eval_runs` | 每次运行的成败/延迟（成功率统计） |
| `monitored_products` | 注册表：调度器监控哪些产品（source/args/metric） |

## 🧭 项目结构

```
competitor-monitor/
├── main.py                  # 入口：手动 / 定时
├── agent/                   # langgraph 图 + prompt
├── tools/                   # 17 个确定性工具
├── collectors/              # 采集器（策略模式）
├── storage/                 # SQLite 封装
├── scheduler/               # APScheduler
├── templates/               # Jinja2 报告模板
├── tests/                   # pytest（64 项）
└── .github/workflows/       # GitHub Actions CI
```

## 📌 已知注意点

- **Steam++ 加速器会劫持 HTTPS**（Windows）→ `CERTIFICATE_VERIFY_FAILED`，退出即可。禁止 `verify=False` 绕过（泄露 token）
- 飞书 webhook 短时间连续调用会被限流，返回误导性的 `19021`，冷却 ~60s 恢复
- GitHub 匿名 API 60 次/小时，建议配 token
- Windows 控制台中文乱码是 GBK 显示问题，日志文件（UTF-8）正常

---

*由 LLM 决策、由代码计算、由人类把关。*
