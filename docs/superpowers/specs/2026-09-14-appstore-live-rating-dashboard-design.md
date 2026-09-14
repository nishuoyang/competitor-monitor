# App Store 实时评分折线图设计规格

日期：2026-09-14
状态：已通过头脑风暴审批

## 1. 目标与范围

在 Web 管理台新增一个独立的「App Store 实时评分」页面：

- 使用独立的应用清单，不复用产品页的应用列表。
- 后台每 30 秒通过 iTunes Search API 采集一次评分。
- 每个应用展示一张独立折线图，使用紧凑卡片网格布局。
- 页面每 10 秒轮询确定性 API，不调用 Agent 或 LLM。
- 支持从 App Store ID 或 App Store 链接添加应用。
- 支持将应用加入现有 `monitored_products` 注册表。

**非目标（YAGNI）**

- 不做评分变化告警、通知或异常检测。
- 不做 App Store 名称搜索。
- 不做 WebSocket；使用轮询即可满足 30 秒采集频率。
- 不做多用户或登录鉴权，沿用本机 `127.0.0.1` 管理模式。
- 不支持同一个 App ID 同时监控多个国家/地区；每个应用只对应一个 storefront。
- 不从实时页面删除 `monitored_products` 中的注册表配置。

## 2. 核心决策

- 独立清单负责 30 秒采集，`monitored_products` 只负责通用巡检、告警和报告。
- 原始 30 秒数据保留 24 小时；24 小时至 30 天保存 5 分钟聚合数据。
- 页面提供全局时间窗口 `1h / 6h / 24h / 7d`。
- 每个窗口每个应用最多返回 300 个点。
- 「加入注册表」是可选同步操作，不改变实时采集来源。
- 实时采集、查询、降采样和注册表同步全部由确定性代码完成。

## 3. 架构与数据流

```text
Web 启动
  -> 读取 appstore_apps(active=1)
  -> 为每个应用注册 30 秒 APScheduler 任务
  -> AppStoreCollector 调用 iTunes Search API
  -> 写 appstore_rating_samples
  -> 同步更新当前 5 分钟 appstore_rating_rollups
  -> 清理超过 24h 的原始点 / 超过 30d 的聚合点

浏览器
  -> GET /api/appstore/overview?window=1h
  -> 读取应用清单 + 最新状态 + 降采样时序
  -> 紧凑卡片网格 ECharts 更新
  -> 每 10 秒重复
```

与现有 Agent 链路完全隔离，不经过 `TaskRunner`、langgraph、prompt 或 Function Calling。

## 4. 数据模型

### 4.1 `appstore_apps`

```sql
CREATE TABLE IF NOT EXISTS appstore_apps (
    app_id TEXT PRIMARY KEY,
    country TEXT NOT NULL,
    name TEXT NOT NULL,
    icon_url TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    last_rating REAL,
    last_rating_count INTEGER,
    last_collected_at TEXT,
    last_error TEXT,
    last_error_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
```

- `app_id` 只保存 Apple 数字 ID，例如 `414478124`。
- `country` 使用两位小写国家或地区代码，例如 `cn`、`us`。
- 页面“移除”采用软删除：设置 `active=0` 并停止 30 秒任务，保留历史数据；
  不影响 `monitored_products`。重新添加同一 `app_id` 时重新激活。

### 4.2 `appstore_rating_samples`

```sql
CREATE TABLE IF NOT EXISTS appstore_rating_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_id TEXT NOT NULL,
    rating REAL NOT NULL,
    rating_count INTEGER,
    collected_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_appstore_samples_app_time
    ON appstore_rating_samples(app_id, collected_at);
```

- 保留 30 秒原始点 24 小时。
- 仅成功采集时写入。

### 4.3 `appstore_rating_rollups`

```sql
CREATE TABLE IF NOT EXISTS appstore_rating_rollups (
    app_id TEXT NOT NULL,
    bucket_start TEXT NOT NULL,
    avg_rating REAL NOT NULL,
    last_rating REAL NOT NULL,
    min_rating REAL NOT NULL,
    max_rating REAL NOT NULL,
    last_rating_count INTEGER,
    sample_count INTEGER NOT NULL,
    PRIMARY KEY (app_id, bucket_start)
);
```

- `bucket_start` 对齐到 5 分钟。
- 每次成功采集使用 upsert 更新当前桶。
- 7 天视图在查询时按动态桶再次汇总，保证单应用不超过 300 点。

## 5. 后端模块

### 5.1 `storage/database.py`

增加三张表的建表语句和确定性 CRUD：

- 应用清单：新增、列表、停用、重新激活、更新采集状态。
- 原始样本：插入、按时间窗口查询、清理。
- 聚合桶：upsert、按时间窗口查询、清理。

继续使用现有 SQLite 单连接和 `threading.Lock`；不新增数据库连接模型。

### 5.2 `appstore_live/service.py`

负责业务编排，不负责 HTTP 路由：

- `parse_app_input(value)`：接受数字 ID 或 App Store 链接，返回 `app_id`。
- `add_app(value, country)`：校验 URL/ID，调用一次 iTunes，同时完成名称/图标校验和首个评分样本写入，再通知调度器注册 30 秒任务。
- `remove_app(app_id)`：将应用设为 `active=0`，移除调度任务，保留历史。
- `collect_app(app_id)`：调用 `AppStoreCollector`，写样本并更新 5 分钟桶。
- `mark_collection_error(app_id, error)`：失败时只更新错误字段，保留历史曲线。
- `sync_to_registry(app_id)`：调用现有 `register_product`。
- `build_overview(window)`：返回卡片状态和降采样后的序列。

### 5.3 App Store 采集器

复用 `collectors/appstore_collector.py`，并补充 `icon_url` 到 `extras`：

- `rating`：平均评分。
- `rating_count`：评分人数。
- `app_name`：应用名称。
- `icon_url`：iTunes `artworkUrl100`。

实时管道直接调用 Collector，不经过 `tools/collector.py` 的 LLM 工具层。

## 6. 后台调度

新增 `webapp/appstore_scheduler.py`，只由 Web 进程使用。

- 使用独立 `BackgroundScheduler`，与现有通用巡检调度器互不影响。
- 每个 active 应用一个任务，任务 ID 为 `appstore-live-{app_id}`。
- 触发器：`IntervalTrigger(seconds=30, jitter=2)`。
- `max_instances=1`、`coalesce=True`、`misfire_grace_time=15`，防止慢请求堆积。
- Web 启动时加载全部 active 应用并注册任务。
- 添加、停用、恢复应用后重建对应任务，不需要重启服务。
- Web 关闭时调用 `shutdown(wait=False)`。
- `create_app(scheduler_enabled=False)` 时不启动该调度器，确保测试零网络。
- 另设每 5 分钟运行一次的清理任务：
  - 删除超过 24 小时的原始样本。
  - 删除超过 30 天的聚合桶。

## 7. API 设计

### 7.1 `GET /api/appstore/apps`

返回：

```json
{
  "apps": [
    {
      "app_id": "414478124",
      "country": "cn",
      "name": "微信",
      "icon_url": "https://...",
      "rating": 4.21,
      "rating_count": 1284000,
      "last_collected_at": "2026-09-14T14:32:30",
      "last_error": null,
      "registered": true,
      "scheduler_running": true
    }
  ],
  "count": 1
}
```

### 7.2 `POST /api/appstore/apps`

请求：

```json
{
  "input": "https://apps.apple.com/cn/app/id414478124",
  "country": "cn"
}
```

- 输入可为纯数字 ID 或 App Store 链接。
- 数字 ID 只允许 ASCII 数字。
- 国家/地区只允许两位小写英文字母。
- iTunes 校验失败返回 `502`，不写清单。
- 重复添加相同 `app_id` 时更新国家、名称和图标，不重复建任务。

### 7.3 `POST /api/appstore/apps/remove?app_id=...`

- 将实时采集清单设为 inactive，保留样本和聚合数据。
- 移除对应调度任务。
- 返回 `{"removed": true, "app_id": "..."}`。
- 不修改 `monitored_products`。

### 7.4 `POST /api/appstore/apps/register?app_id=...`

- 将应用同步到 `monitored_products`：
  `product_id=appstore:{app_id}`、`source=appstore`、`metric=rating`、
  `args={"app_id": app_id, "country": country}`。
- 幂等；已存在时 upsert。
- 返回 `{"registered": true, "product_id": "appstore:..."}`。

### 7.5 `GET /api/appstore/overview?window=1h`

支持 `1h`、`6h`、`24h`、`7d`。

返回：

```json
{
  "window": "1h",
  "refresh_seconds": 10,
  "collection_seconds": 30,
  "apps": [
    {
      "app_id": "414478124",
      "name": "微信",
      "rating": 4.21,
      "rating_count": 1284000,
      "change": 0.03,
      "last_collected_at": "2026-09-14T14:32:30",
      "stale": false,
      "last_error": null,
      "registered": true,
      "points": [
        {"t": "2026-09-14T14:31:30", "rating": 4.21, "rating_count": 1284000}
      ]
    }
  ],
  "scheduler": {
    "running": true,
    "next_run_at": "2026-09-14T14:33:00"
  }
}
```

降采样规则：

- `1h`：读取 30 秒样本；最多 120 点。
- `6h`：读取样本后按等时桶聚合，目标不超过 300 点。
- `24h`：读取 5 分钟聚合，约 288 点。
- `7d`：将 5 分钟聚合按动态桶再次汇总，保证不超过 300 点。

实现统一使用 `MAX_POINTS=300`：若原始数据超过上限，则按
`ceil(total_points / MAX_POINTS)` 个时间单元聚合，保证每个窗口每个应用
返回不超过 300 个有效点。

`change` 为当前点减去窗口内第一个有效点。

## 8. 前端页面

新增页面：`/appstore`，侧边栏名称「App Store」。

布局遵循已批准的紧凑卡片网格：

- 桌面 3 列，平板 2 列，移动端 1 列。
- 顶部：标题、采集/刷新状态、添加应用按钮。
- 时间窗口分段控件：`1h / 6h / 24h / 7d`。
- 卡片内容：
  - 图标、应用名、国家/地区、Apple App ID。
  - 当前评分、评分人数、窗口内变化值。
  - 最后采集时间及 `最新 / 延迟 / 异常` 状态。
  - 独立 ECharts 折线图。
  - 「加入注册表 / 已加入」和「移除」操作。
- 添加应用表单：
  - App Store 链接或数字 ID。
  - 国家/地区代码。
  - 内联校验错误。
- 空状态：提示添加第一个 App Store 应用。

交互：

- 页面加载后调用一次 `overview`。
- 每 10 秒轮询一次，不重建 DOM 和图表。
- ECharts 使用 `setOption` 原地更新。
- 使用 `IntersectionObserver`，只有进入视口的卡片才初始化图表。
- 切换时间窗口时只更新所有已初始化图表的数据。
- 采集失败时显示旧曲线和异常状态，不清空图表。
- 卡片不足两个有效点时显示“等待更多数据”，不绘制空白折线。

## 9. 错误处理与边界

- 无效 App ID/链接：HTTP 400，表单内显示错误。
- iTunes 查询无结果或网络失败：HTTP 502，不新增应用。
- 后台采集失败：保留历史数据，更新 `last_error` 和 `last_error_at`。
- 轮询失败：页面保留上一次成功数据，并在顶部显示连接错误。
- 同一 App Store 请求超过 30 秒：APScheduler 不叠加新实例。
- 停用应用时，即使调度任务已不存在也应幂等成功。
- 加入注册表时，应用必须存在；不存在返回 404。
- 数据库时间格式沿用现有本地 ISO-8601 naive timestamp。

## 10. 测试计划

### 10.1 数据库与聚合

- 三张表可创建。
- 应用清单 upsert/list/delete。
- 30 秒样本插入与 24 小时过滤。
- 当前 5 分钟桶 upsert 的 avg/min/max/last/sample_count 正确。
- 清理任务只删除过期数据。

### 10.2 服务层

- 纯数字 ID 和 App Store URL 解析。
- 非法输入、非法国家代码拒绝。
- iTunes fixture 成功时写清单、样本和聚合。
- iTunes fixture 失败时保留旧历史并记录错误。
- 加入注册表调用现有 `register_product` 且幂等。
- 移除实时清单不删除 `monitored_products`，历史数据仍可保留。

### 10.3 API

- `apps` 列表结构。
- 添加、重复添加、停用、注册表同步闭环。
- `overview` 四个窗口返回点数和结构符合上限。
- 404/400/502 错误路径。
- `scheduler_enabled=False` 时无后台网络任务。

### 10.4 调度器

- 添加应用后注册 30 秒任务。
- 停用应用后移除任务，历史数据仍存在。
- `max_instances=1`、`coalesce=True`、`jitter` 配置存在。
- 清理任务每 5 分钟注册。

### 10.5 前端

- 页面路由和关键 DOM 元素存在。
- API 数据映射到卡片和折线图。
- 时间窗口切换。
- 添加表单错误显示。
- 使用 Playwright 验证桌面 3 列、移动端 1 列、图表非空、轮询更新不重建 DOM。

### 10.6 回归

- 现有产品、告警、通知、HITL 页面行为不变。
- 通用调度器仍按原配置运行，不受 30 秒 App Store 调度影响。
- 本机全量 `pytest` 通过；既有日期敏感失败单独报告。

## 11. 文件变更预估

- 修改 `storage/database.py`：新增表和方法。
- 新增 `appstore_live/__init__.py`。
- 新增 `appstore_live/service.py`：业务编排、降采样与注册表同步。
- 新增 `webapp/appstore_scheduler.py`：独立 30 秒调度器。
- 修改 `webapp/app.py`：生命周期接入新调度器。
- 修改 `webapp/api.py`：新增 5 个 API 端点。
- 修改 `webapp/pages.py`：新增 `/appstore`。
- 新增 `webapp/templates/appstore.html`。
- 新增 `webapp/static/appstore.js`。
- 修改 `webapp/templates/base.html`：侧边栏入口。
- 修改 `webapp/static/app.css`：卡片网格与状态样式。
- 修改 `collectors/appstore_collector.py`：补充 `icon_url`。
- 新增或修改对应测试文件。

## 12. 验收标准

- 服务启动后，每个 active App Store 应用每 30 秒产生一个新评分点。
- 页面无需刷新即可在下一个 10 秒轮询周期看到新点。
- 每个应用使用独立折线图，应用数量增加时使用响应式卡片网格。
- 切换 `1h / 6h / 24h / 7d` 时后端每个应用返回点数不超过 300。
- 原始数据 24 小时后被清理，5 分钟聚合保留到 30 天。
- 添加、移除和加入注册表功能可从页面完成。
- 全流程不调用 Agent、LLM、prompt 或 Function Calling。
