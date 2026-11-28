# 快速上手：三种数据源巡查全流程

本指南带你从零开始，用这个项目巡查竞品的三类数据：**GitHub Release（版本发布）、电商价格、App Store 评分**。
所有命令都是复制即用的完整形式，附注释说明每步在干什么、会看到什么。

---

## 0. 这个项目是干什么的（30 秒理解）

一个**竞品监控机器人**。你告诉它盯谁（仓库/商品/App），它每天自动：

1. **采集**数据（调 GitHub API / 价格接口 / iTunes API）
2. 和**历史基线**对比（30 天均值），偏差超 10% 判异常
3. **告警**：普通异常直接推送到飞书/钉钉群；严重异常（critical）先**暂停问你**（approve 才发）
4. 每次巡检生成一份**报告**（Markdown/HTML），记录到 `data/reports/`

> 核心原则：**AI 只做决策，所有计算都是代码做的**。不用担心它算错价格。

---

## 1. 环境准备（一次性）

### 1.1 装依赖

```bash
# 在项目根目录执行（Windows 用 cmd/PowerShell 或 Git Bash 均可）
pip install -r requirements.txt

# 装 pytest 以便跑测试验证环境（可选但推荐）
pip install pytest
```

### 1.2 配置 .env

```bash
# 生成配置文件
cp .env.example .env
```

然后编辑 `.env`，**必填**：

```
# ① 必填：你的 AI 模型 API key（支持 OpenAI 或 DeepSeek 等兼容服务）
OPENAI_API_KEY=sk-xxxxxx

# ② 建议：GitHub token，否则匿名调用 1 小时只能 60 次
GITHUB_TOKEN=ghp_xxxxxx
```

**可选**（不填也能跑，只是推送走控制台）：
```
# 飞书/钉钉群机器人 webhook（群设置里添加"自定义机器人"获得）
FLYBOOK_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/xxxx
FLYBOOK_WEBHOOK_SECRET=xxxx          # 若开启"签名校验"
DINGTALK_WEBHOOK_URL=https://oapi.dingtalk.com/robot/send?access_token=xxxx
DINGTALK_WEBHOOK_SECRET=SECxxxxxx
```

### 1.3 验证环境（30 秒）

```bash
# 默认 484 项本地测试通过（另 8 项网络测试默认跳过）
python -m pytest
```

---

## 2. 第一次跑通（最小验证）

```bash
# 让机器人巡检一次 GitHub 仓库 facebook/react 的最新版本
python main.py --repo "facebook/react" --check
```

**你会看到**：
```
------------------------------------------------------------
【检查报告】
- 目标: github:facebook/react
- 检查项: 最新版本号（latest_version）
- 发现: 当前版本 v19.2.8 ...（与 30 天基线对比）
- 结论: 无异常 / 已告警
------------------------------------------------------------
```

如果一切正常，`data/reports/` 下会多一个 `report-时间戳.md` 报告文件。

> **注意**：如果报 `CERTIFICATE_VERIFY_FAILED`，多半是电脑上的加速器（如 Steam++）劫持了网络。退出加速器再试，别改代码。

---

## 3. 三种数据源巡查流程

### 3.1 GitHub Release（版本发布）📦

**适合**：盯开源竞品的发版节奏——发了什么版本、几时发的、发了什么内容。

```bash
# ① 手动巡检一次（临时看一下，不纳入定时）
python main.py --repo "facebook/react" --check

# ② 自由任务：一次盯多个仓库，让 AI 综合对比
python main.py --task "检查 facebook/react 和 vercel/next.js 的最新版本，对比历史，有异常就告警" --check

# ③ 纳入定时巡检（推荐长期用）
#    product_id 格式: github:仓库名
#    source 固定为 github，metric 固定为 latest_version
#    --product-args 传仓库的 owner 和 repo（注意 JSON 引号）
python main.py --register "github:facebook/react" github latest_version --product-args '{"owner": "facebook", "repo": "react"}'
python main.py --register "github:vercel/next.js" github latest_version --product-args '{"owner": "vercel", "repo": "next.js"}'
```

### 3.2 电商价格（SKU 调价监控）💰

**两种价格源**：

| 源 | 说明 | 适用 |
| --- | --- | --- |
| `demo` | 内置模拟价格（每天变化但可复现） | **练手/测试**，不连真实电商 |
| `http` | 调你自己的价格接口 | 接真实电商/内部目录系统 |

**真实价格接口要求**（用 http 源时你的服务需提供）：
```
GET {base_url}/products/{sku}/price
返回: {"price": 123.45, "currency": "CNY"}
```

**没有现成接口？用项目自带的演示服务**（零依赖，改 CSV 即改价）：

```bash
# ① 启动价格服务（默认读 scripts/prices.csv，端口 8000）
python scripts/price_server.py

# ② 验证（另开一个终端）
curl "http://localhost:8000/products/P1001/price"
# → {"price": 99.9, "currency": "CNY"}

# ③ 接入巡检（注意：base_url 不带 /api，直接到服务根）
python main.py --task "检查 SKU P1001 的价格（http 源，base_url 为 http://localhost:8000），与基线对比，异常则告警" --check
```

- 改 `scripts/prices.csv` 里的价格，**不用重启服务**，下次请求立即生效
- 服务要常驻（另开终端或 `nohup`），项目巡检时才能访问到

**想要自己的价格服务？** 任何返回上述 JSON 格式的 HTTP 服务都行——可以是爬虫（自己写脚本抓竞品页面）、内部库存系统的 API、或第三方价格数据服务。只要满足契约，项目就接得上。

```bash
# ① 手动巡检（demo 源，先体验完整流程）
python main.py --task "检查 SKU P1001 的价格（demo 源），与基线对比，异常则告警" --check

# ② 手动巡检（http 源，接你的真实价格接口）
python main.py --task "检查 SKU P1001 的价格（http 源，base_url 为 https://catalog.example.com/api），与基线对比，异常则告警" --check

# ③ 纳入定时巡检
#    product_id 格式: ecommerce:SKU编号
python main.py --register "ecommerce:P1001" ecommerce_demo price
python main.py --register "ecommerce:P1001" ecommerce_http price --product-args '{"base_url": "https://catalog.example.com/api", "sku": "P1001"}'
python main.py --register "ecommerce:P1001" ecommerce_feed price --product-args '{"sku": "P1001", "feed_url": "https://shop.example/feed.csv"}'
python main.py --register "ecommerce:P1001" ecommerce_jsonld price --product-args '{"url": "https://shop.example/p/1001", "sku": "P1001"}'
```

### 3.3 App Store 评分（用户口碑监控）⭐

**适合**：盯竞品 App 的评分变化——口碑崩了往往先于营收出问题。

```bash
# ① 手动巡检（app_id 是 App Store 里的数字 ID，见下方查找方法）
python main.py --task "检查 App Store 应用 284882215 的评分，与基线对比，异常则告警" --check

# ② 纳入定时巡检
python main.py --register "appstore:284882215" appstore rating --product-args '{"app_id": "284882215"}'
```

**怎么找 app_id**：App Store 网页版打开该 App 的页面，地址栏 URL 里的数字就是，例如：
`https://apps.apple.com/cn/app/facebook/id284882215` → app_id = `284882215`

---

## 4. 定时巡检（每天固定时间 / 分钟间隔）

注册好产品后（第 3 节 ③ 步），一条命令启动：

```bash
# 查看已注册的产品（active 的才会被巡检）
python main.py --list-products
# 输出示例：
# [active] github:facebook/react  source=github metric=latest_version args={'owner': 'facebook', 'repo': 'react'}
# [active] ecommerce:P1001        source=ecommerce_demo metric=price args={}
# [active] appstore:284882215     source=appstore metric=rating args={'app_id': '284882215'}

# 每日固定时间巡检（默认 09:00，可改 .env 的 SCHEDULE_HOUR/SCHEDULE_MINUTE）
python main.py --schedule

# 想启动时立刻先跑一轮再进入定时循环：
python main.py --schedule --schedule-now

# 从当前时间起，每 10 分钟巡检一次所有 active 产品
python main.py --schedule --interval-minutes 10 --start-now

# 从每天 09:00 起每小时巡检一次
python main.py --schedule --interval-minutes 60 --start-at 09:00

# 停止：Ctrl+C
```

分钟间隔同样可通过 `.env` 配置，CLI 与 Web 共用：
`SCHEDULE_INTERVAL_MINUTES`（0 = 每日 cron，10/60/1440 分别表示 10 分钟/1 小时/1 天）、
`SCHEDULE_START_NOW`（1 = 从启动时刻起算，0 = 以 `SCHEDULE_HOUR:SCHEDULE_MINUTE` 为锚点）。
固定锚点已过时，IntervalTrigger 会自动对齐到下一个间隔分钟（例如锚点 09:00、间隔 10 分钟、
10:05 启动时首轮在 10:10）。
`--start-now` 的锚点是启动分钟，首次调度发生在下一个整分钟间隔；需要启动瞬间立即补一轮时，
再叠加 `--schedule-now`。

Web 管理台概览页的「定时巡检」面板可完成同样的设置：保存后写入 `scheduler_settings` 表并立即重建
运行中的 Web 调度任务；此后 `--serve` 启动会优先使用该表，CLI `--schedule` 仍只读 `.env`/命令行参数。

**管理注册表**：
```bash
# 暂停某个产品的监控（历史数据保留）
python main.py --unregister "github:facebook/react"

# 重新启用：重新 register 同 product_id 即可
python main.py --register "github:facebook/react" github latest_version --product-args '{"owner": "facebook", "repo": "react"}'
```

> 定时任务遇到 critical 告警会**自动放行**（不等人确认），保证无人值守不卡住。
> 手动 `--check` 才会暂停等你 approve/reject。

---

## 5. Web 管理台（浏览器操作，可选）

不想敲命令行？`--serve` 给你一个本机网页控制台：

```bash
python main.py --serve
```

打开浏览器访问 http://127.0.0.1:8000，五个页面：

| 页面 | 能做什么 |
| --- | --- |
| 📊 概览 | 活跃产品数 / 今日告警 / 待确认数 / 通知成功率；「⚡ 立即巡检全部」按钮；最近告警 |
| 📦 产品 | 注册 / 暂停 / 恢复产品；单产品「⚡ 巡检」；点「详情」看 30 天指标曲线（含基线虚线） |
| 🔔 告警 | 筛选（级别/时间/产品）；**待确认区**：critical 告警点 approve（推送飞书/钉钉）或 reject |
| 📮 通知 | 7 天发送成功率、按通道统计、每条发送记录（失败原因可见） |
| ⭐ App Store | 独立实时评分清单；添加/移除应用；每应用折线图；可选加入 `monitored_products` |

要点：

- **临界确认（HITL）在网页完成**：手动或定时巡检遇到 critical 告警会暂停，网页「待确认」区出现，等你 approve / reject；超时未处理**自动 reject**（默认 30 分钟，`.env` 配 `HITL_TIMEOUT_MINUTES` 可调）
- **仅本机访问**：默认绑定 127.0.0.1（`WEB_HOST` / `WEB_PORT` 可调端口）；没有登录鉴权，不要绑定 0.0.0.0
- 网页里触发巡检后，运行结果看「告警」页和「通知」页；也可查 `data/monitor.db`
- `--serve` 自带定时巡检（与 `--schedule` 同配置，支持每日 cron 或分钟间隔，详情见第 4 节），CLI 原有用法不受影响
- 概览页「定时巡检」保存后立即重挂 APScheduler 任务，无需重启 Web 服务

### App Store 实时评分（`/appstore`）

操作路径：

1. 运行 `python main.py --serve`，打开 http://127.0.0.1:8000/appstore。
2. 点「添加应用」，输入 Apple 数字 App ID（如 `284882215`）或完整 App Store 链接（如 `https://apps.apple.com/cn/app/facebook/id284882215`）。
3. 选择国家/地区 storefront，例如 `cn`、`us`、`jp`；保存时会先调用一次 iTunes Search API 校验并写入首个评分点，失败不会新增清单。
4. 每个应用显示独立卡片和折线图。Web 后台每 30 秒采集一次，页面每 10 秒轮询一次；采集失败时保留旧曲线并显示异常状态。
5. 点「加入注册表」可将 `appstore:{app_id}` 同步到 `monitored_products`，供通用定时巡检、告警和报告使用；该操作幂等，不会改变实时评分页的采集来源。
6. 点「移除」会停止该应用的实时采集并保留历史曲线；它不会删除 `monitored_products` 中的注册项，也不会删除历史数据。需要停止通用巡检时，去「产品」页暂停对应产品。

时间窗口含义：

| 窗口 | 数据来源 | 说明 |
| --- | --- | --- |
| `1h` | 30 秒原始样本 | 查看最近 1 小时的短时波动 |
| `6h` | 30 秒原始样本 | 查看最近 6 小时；数据过多时由后端降采样 |
| `24h` | 5 分钟聚合桶 | 原始样本只保留 24 小时，24 小时视图读取聚合数据 |
| `7d` | 5 分钟聚合桶 | 聚合数据保留 30 天，7 天视图再次降采样 |

每个窗口、每个应用最多返回 300 个点。实时评分链路全部由确定性代码完成，不经过 Agent 或 LLM。

---

## 6. 看结果（告警、报告、质量）

### 5.1 告警推送

- 配置了飞书/钉钉 webhook → 异常自动推送到群
- 没配置 → 打印在控制台
- **critical 告警**（严重回归，如价格暴跌 50%）：手动巡检时暂停，等你输入：

```
[HITL] Critical 告警待确认
  product: ecommerce:P1001
  detail : 价格下跌 38.42%...
发送该告警通知？(approve/reject) [reject]:   ← 输入 approve 才推送
```

- 同一产品同一类型告警 24 小时内只发一次；**重复出现自动升级**（warning→critical）

### 5.2 报告文件

每次巡检生成一份，位置 `data/reports/`：
```
report-20260807-231738.md      # Markdown 版
report-20260807-231738.html    # HTML 版（浏览器打开，样式更好看）
```

### 5.3 巡检质量（成功率统计）

```bash
# 查看最近 7 天所有巡检的成功率/平均耗时
python main.py --task "查询巡检成功率评估" --check
# 或直接查库：
python -c "from tools.eval import eval_summary; print(eval_summary(7))"
```

---

## 7. 萌新常见问题速查

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `CERTIFICATE_VERIFY_FAILED` | 加速器（Steam++ 等）劫持 HTTPS | 退出加速器重试 |
| `OPENAI_API_KEY is not set` | 没配 .env | `cp .env.example .env` 填 key |
| GitHub 报 403 | 匿名调用超 60 次/小时 | `.env` 配 `GITHUB_TOKEN` |
| 飞书 19021 | sign 未 URL 编码，base64 中的 `+` `/` `=` 被 query 解码篡改 | 已修：`quote(sign, safe='')`；不要误判为限流或风控 |
| 控制台中文乱码 | Windows 显示问题 | 看 `data/reports/` 里的文件（内容正常） |
| 不知道产品该用什么 source | — | github / ecommerce_demo / ecommerce_http / ecommerce_feed / ecommerce_jsonld / appstore |

---

## 8. 三源对比速查表

| | GitHub Release | 电商价格 | App Store 评分 |
| --- | --- | --- | --- |
| product_id | `github:owner/repo` | `ecommerce:SKU` | `appstore:APP_ID` |
| source | `github` | `ecommerce_demo` / `ecommerce_http` | `appstore` |
| metric | `latest_version` | `price` | `rating` |
| 手动一次 | `--repo owner/repo --check` | `--task "检查 SKU xxx..."` | `--task "检查 App id..."` |
| 注册定时 | `--register "github:o/r" github latest_version --product-args '{"owner": "o", "repo": "r"}'` | `--register "ecommerce:S" ecommerce_demo price` | `--register "appstore:ID" appstore rating --product-args '{"app_id": "ID"}'` |
| 判异常方式 | 升级→info / 回退→critical（`compare_version_change` 确定性判定） | 价格偏离基线 10% | 评分偏离基线 |

---

## 9. 场景模拟演示脚本

`scripts/demo/` 提供离线、确定性、不依赖 LLM / 网络 / webhook 的演示脚本，
覆盖三种数据源的各种情况（版本升级/回退、价格暴涨/暴跌、评分稳定/暴跌，
以及去重、告警升级、HITL 门控、通知等完整流水线）：

```bash
python scripts/demo/demo_github_release.py   # GitHub Release 8 种场景
python scripts/demo/demo_price.py            # 电商价格 7 种场景
python scripts/demo/demo_appstore.py         # App Store 评分 5 种场景
python scripts/demo/demo_agent_pipeline.py   # 完整流水线 4 种场景（脚本化 LLM 驱动真实图）
```

每次运行重置独立的 `data/demo.db`，不触碰真实 `data/monitor.db`；
通知走控制台，流水线演示会临时屏蔽 webhook URL，不会往真实群发消息。
详见 `scripts/demo/README.md`。

---

*最后核对：2026-09-15。项目当前状态与验证基线见 [project-overview.md](project-overview.md)。*
