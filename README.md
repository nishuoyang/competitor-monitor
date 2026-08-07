# Competitor Monitor Agent

多源数据竞品监控与异常告警 Agent。基于 ReAct + OpenAI Function Calling：LLM 只做决策与编排，所有精确计算和数据操作由确定性代码完成。

## 架构

```
competitor-monitor/
├── main.py                  # 入口：手动检查 / 定时调度
├── agent/
│   ├── core.py              # ReAct 循环 + 工具分发
│   └── prompts.py           # System Prompt（"竞品监控分析师"）
├── tools/
│   ├── collector.py         # 采集工具（GitHub Release）
│   ├── baseline.py          # 基线查询 + compare_metrics 精确比较
│   ├── alert.py             # 告警创建 + 24h 去重
│   └── notifier.py          # 通知推送（阶段 1：控制台）
├── collectors/
│   ├── base.py              # 采集器基类 + 工厂（策略模式）
│   ├── github_collector.py  # GitHub Release 采集器
│   └── appstore_collector.py# 预留（阶段 2）
├── storage/database.py      # SQLite 封装（raw_data / baselines / alerts）
├── scheduler/job.py         # APScheduler 定时任务（阶段 2）
├── templates/report.md.j2   # Jinja2 报告模板
├── tests/                   # pytest 测试套件
│   ├── conftest.py          # 临时 DB fixture（隔离，不污染 data/）
│   ├── test_database.py     # 建表 / CRUD / 去重 / eval 聚合
│   ├── test_baseline.py     # compare_metrics 边界 / Isolation Forest
│   ├── test_collectors.py   # 采集器工厂 / demo 确定性 / 真实 API（-m network）
│   ├── test_notifier.py     # 飞书/钉钉签名向量 / 通道跳过
│   ├── test_alert.py        # 告警创建 / 24h 去重
│   ├── test_report.py       # 模板渲染 / 落盘
│   ├── test_agent_hitl.py   # langgraph HITL：critical 暂停 / approve / reject
│   └── test_eval.py         # 成功率聚合
├── pytest.ini               # 测试配置（network 标记默认跳过）
├── config.py                # 环境变量配置
├── .env.example
└── requirements.txt
```

## 安装

```bash
pip install -r requirements.txt
cp .env.example .env   # 填入 OPENAI_API_KEY
```

## 使用

```bash
# 手动巡检一个仓库（采集 → 基线对比 → 异常告警 → 控制台通知）
python main.py --repo "facebook/react" --check

# critical 告警时 CLI 暂停确认（默认 120s 超时自动拒绝，0=无限等）
python main.py --repo "facebook/react" --check --approval-timeout 60

# 自由任务
python main.py --task "检查 facebook/react 和 vercel/next.js 的最新版本，对比基线，异常则告警"

# 阶段 2：定时巡检（APScheduler）
# 每日 9:00 自动巡检（可多仓库，Ctrl+C 停止）
python main.py --schedule "facebook/react" "vercel/next.js"

# 启动时立即先跑一轮，再进入每日循环
python main.py --schedule "facebook/react" --schedule-now
```

时间在 `.env` 配：`SCHEDULE_HOUR` / `SCHEDULE_MINUTE`。单次巡检失败不影响调度器（错误记录日志后继续）。

## 测试

```bash
pip install pytest
python -m pytest          # 46 项本地测试（临时 DB 隔离，~4s）
python -m pytest -m network   # +2 项真实 API 测试（GitHub / iTunes）
```

- 网络测试（`@pytest.mark.network`）默认跳过，显式 `-m network` 触发
- 测试用 `tmp_path` 临时 SQLite，不污染 `data/monitor.db`
- HITL 分支用脚本化 fake LLM 跑真实 langgraph 图，零 API 成本

## 数据流

```
collect_latest_release (GitHub API, tenacity 重试×3)
        │  {"product_id": "github:facebook/react", "metric": "latest_version",
        │   "value": "v19.0.0", "collected_at": ...}
        ▼
raw_data 表 ──► get_baseline(product_id, metric, days) ──► 均值基线
        ▼
compare_metrics(current, baseline, threshold=0.1)  ← 纯代码精确比较，禁止 LLM 计算
        ▼ 异常？
create_alert(product_id, severity, detail)   ← 同 product+type 24h 内自动去重
        ▼
send_console_alert(message)                  ← 阶段 2 替换为飞书/钉钉 Webhook
```

## 设计要点

- **采集器策略模式**：统一返回 `{"product_id", "metric", "value", "collected_at"}`，新增数据源只需继承 `Collector` 并在工厂注册。
- **数值比较全部在代码中**：`compare_metrics` 是唯一比较入口，LLM 不碰数学。
- **工具 docstring = Function Calling description**：工具函数注释即 OpenAI 工具描述。
- **tenacity 指数退避**：网络请求最多重试 3 次。
- **告警去重**：`alerts` 表按 `(product_id, alert_type)` 在去重窗口内抑制重复告警。
- **单线程 SQLite**：`Database` 内部加锁，供 Agent 循环安全复用。

## 阶段 2 预留接口

| 能力 | 预留位置 |
| --- | --- |
| APScheduler 定时巡检 | `scheduler/job.py`（已实现，`python main.py --schedule`） |
| 电商价格 / App Store 采集器 | `collectors/ecommerce_collector.py`（已实现，`demo`/`http` 两源）、`collectors/appstore_collector.py`（已实现，iTunes API） |
| 飞书 / 钉钉 Webhook | `tools/notifier.py` `send_webhook_alert`（已实现，`.env` 配 `FLYBOOK_WEBHOOK_URL` / `DINGTALK_WEBHOOK_URL`，均支持 HMAC 加签） |
| Human-in-the-Loop | `agent/core.py` langgraph `interrupt()`（已实现：仅 critical 暂停，CLI 确认，超时自动拒绝） |
| Jinja2 报告模板 | `templates/report.md.j2` + `tools/report.py`（已实现，`generate_report` 落盘 `data/reports/`） |
| Isolation Forest 统计异常检测 | `tools/baseline.py` `detect_outliers`（已实现，需 10+ 数据点，`sklearn` 依赖） |
| 自动化评估（Task Success Rate） | `tools/eval.py`（已实现：每次运行自动记录 `eval_runs` 表，`eval_summary` 查成功率/延迟） |

## 数据库表

| 表 | 用途 | 关键字段 |
| --- | --- | --- |
| `raw_data` | 每次采集的原始观测 | product_id, metric, value(JSON), collected_at |
| `baselines` | 计算好的基线缓存 | (product_id, metric, window_days) 主键, value, updated_at |
| `alerts` | 告警记录 | product_id, alert_type, severity, detail, created_at |

## 说明

- GitHub API 无 token 时限额 60 次/小时；建议 `.env` 配置 `GITHUB_TOKEN`。
- App Store 采集器为阶段 2 预留内容，接口已预留但未实现。
