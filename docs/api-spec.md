# API 服务化规格 · 把巡检能力从 CLI 提升为作业式 REST 接口

- **状态**：Draft（待实施，尚未动代码）
- **日期**：2026-11-28
- **相关代码**：`main.py`、`webapp/app.py`、`webapp/api.py`、`webapp/hitl.py`、`webapp/security.py`、`storage/database.py`、`config.py`
- **相关文档**：[project-overview.md](project-overview.md) · [interview-talk.md](interview-talk.md) · [adr/0003-single-writer-sqlite.md](adr/0003-single-writer-sqlite.md)
- **影响范围**：新增 `api/`、`service/` 两个包；`webapp/` 降级为兼容层；`agent_runs` 表加列（迁移 v3）

---

## 1. 为什么做这件事

项目已经有 FastAPI，缺的不是框架，而是**能力边界放错了位置**。

一个本该作为服务被调度、被集成、被重复调用的巡检引擎，目前的主入口是终端命令：

```bash
python main.py --repo "facebook/react" --check
```

这条路径同步阻塞、HITL 审批靠 `input()` 读 stdin、结果只能靠人盯着终端。`webapp/` 里那 20 多个路由是给自家 Jinja2 页面取数用的**界面后盾**，不是对外契约——响应体是裸 `dict`，没有 `response_model`，鉴权默认关闭，路径没有版本。

结论：`/api/*` 服务于一个页面，`/v1/*` 要服务于任何调用方。

---

## 2. 现状与差距（实测）

| 维度 | 现状 | 差距 |
|---|---|---|
| 框架 | `fastapi==0.141.1` + `uvicorn==0.52.4` 已就位 | 无需引入，只需分层 |
| 主入口 | `main.py` 的 `--check` / `--task` | 无法被程序调用，只能被人敲 |
| 响应契约 | 请求体有 Pydantic，响应几乎全是裸 `dict` | 无 `response_model`，OpenAPI 不可信 |
| 鉴权 | `webapp/security.py` 可选 token + CSRF + 限流，`WEB_AUTH_ENABLED` 默认 `False` | 对外服务不能默认不开 |
| 长任务 | `TaskRunner` 是 `ThreadPoolExecutor`，`PendingRegistry` 内存态 + SQLite 恢复 | job 定义不跨重启；无幂等 |
| HITL | `hitl_pending(token, thread_id, deadline, status)` 已落库 | 入口只有 web 页面和 stdin，没有机器接口 |
| 部署 | 无 Dockerfile、无编排 | 无法一条命令起服务 |

**已有的好东西必须复用，不要重造**：

- `hitl_pending` 表的 `token` 天然就是 `approval_token`，`deadline` 就是 `expires_at`，`status` 的 `pending|approved|rejected|expired` 正好覆盖 HITL 全部终态。**不新建审批表。**
- `agent_runs` 表已有 `run_id` / `thread_id` / `task` / `product_id` / `status` / 成本指标，是最合适的聚合根。**不新建 run 表。**
- `storage/database.py` 已有 `schema_version` + 编号迁移机制（当前 version=2），新列走 v3 即可。
- `webapp/security.py` 的 `RateLimiter`（滑动窗口、线程安全）可直接复用到 `/v1`。

---

## 3. 目标与非目标

### 目标

1. 巡检可从 HTTP 提交并异步执行，请求立即返回，不阻塞。
2. HITL 决策可走 HTTP，彻底摆脱 stdin。
3. 对外契约完整：`response_model` 全覆盖、领域错误码、`/v1` 版本化。
4. 幂等：调度器重试不产生重复巡检、不重复告警。
5. 容器化：`docker compose up` 一条命令起服务。

### 非目标（写清楚是为了防止范围膨胀）

| 不做 | 理由 |
|---|---|
| Celery / Redis / Kafka / K8s | 单机巡检的量级不需要；有界线程池 + 429 背压足够。**"为什么不上"本身就是可讲的取舍。** |
| 改 `tools/` `storage/` `collectors/` `agent/` `explain/` 的业务逻辑 | 只在 `service/` 层调用，保住 346 项测试的语义 |
| 重写 `webapp/` 前端 | 原生 JS + Jinja2，ES module 化风险高于收益（见 project-overview 已知限制） |
| 删除 `/api/*` | 必须继续工作，改成内部调用 `service/` |
| 多租户 / 用户体系 | 单机单用户语义，加 `owner` 会污染检索与存储层 |
| 分布式任务队列 | 与 ADR 0003「SQLite 单写者」一致，不引入第二个状态源 |

---

## 4. 资源与状态机

### 4.1 run 资源

```json
{
  "run_id": "01JC4X8Q2M",
  "status": "queued",
  "product_id": "github:facebook/react",
  "task": "check github:facebook/react latest_version",
  "source": "api",
  "created_at": "2026-11-28T15:30:00",
  "started_at": null,
  "finished_at": null,
  "approval": null,
  "metrics": {
    "tool_calls": 0,
    "prompt_tokens": 0,
    "completion_tokens": 0,
    "latency_ms": 0
  },
  "error": null,
  "_links": {
    "self": "/v1/runs/01JC4X8Q2M",
    "events": "/v1/runs/01JC4X8Q2M/events",
    "report": "/v1/runs/01JC4X8Q2M/report",
    "alerts": "/v1/runs/01JC4X8Q2M/alerts"
  }
}
```

`approval` 仅在 `waiting_hitl` 时有值：

```json
{
  "token": "9f3a...",
  "expires_at": "2026-11-28T16:00:00",
  "pending_alerts": 2
}
```

### 4.2 状态映射（**最容易踩的坑**）

`agent_runs.status` 的内部枚举是 `created|running|paused|approved|rejected|done|failed`，与本规格的对外状态不一致。

**决定：不改内部枚举，加一层映射。** 改枚举会同时打断 launcher、webapp 前端、`tests/test_stage2_features.py` 与 `tests/test_webapp.py` 的断言——收益为零。

| 对外状态 | 内部取值 | 说明 |
|---|---|---|
| `queued` | `created` | 已入库，等待线程池 |
| `running` | `running` | 图执行中 |
| `waiting_hitl` | `paused` | `interrupt()` 挂起，等人工 |
| `succeeded` | `done` / `approved` / `rejected` | 三种都算正常终止（rejected 表示人拒绝了通知，巡检本身成功） |
| `failed` | `failed` | 执行异常或 MAX_STEPS 耗尽 |
| `cancelled` | 新增 `cancelled` | 唯一需要新增的内部取值 |

对外状态机：

```
queued ──► running ──► succeeded
  │           │
  │           ├──► waiting_hitl ──► succeeded
  │           │                      (approve / reject / timeout)
  │           └──► failed
  └──► cancelled
```

`cancelled` 只允许从 `queued` / `running` / `waiting_hitl` 进入；终态不可撤销，重复 cancel 返回 `409 RUN_NOT_CANCELLABLE`。

> **注意**：`rejected` 映射为 `succeeded` 是刻意的。拒绝的是"发通知"这个动作，不是巡检本身。把 rejected 归到 failed 会让调度统计误判巡检失败率。

---

## 5. 接口清单

所有路径前缀 `/v1`。除 `/livez`、`/readyz` 外均需鉴权。

### 5.1 运行

| 方法 | 路径 | 说明 | 成功码 |
|---|---|---|---|
| POST | `/v1/runs` | 提交巡检（异步） | 202 |
| GET | `/v1/runs/{run_id}` | 查询状态 | 200 |
| GET | `/v1/runs` | 列表（`status` / `product_id` / `limit`） | 200 |
| GET | `/v1/runs/{run_id}/events` | SSE 事件流 | 200 |
| POST | `/v1/runs/{run_id}/cancel` | 取消 | 202 |
| GET | `/v1/runs/{run_id}/report` | 取报告（`format=md\|html\|json`） | 200 |
| GET | `/v1/runs/{run_id}/alerts` | 本次产出的告警 | 200 |

提交请求体（`product_id` 与 `task` 二选一，都给则以 `task` 为准）：

```json
{
  "product_id": "github:facebook/react",
  "task": null,
  "hitl_policy": "web_queue"
}
```

`hitl_policy` 省略时使用 **`web_queue`**（见下方实施记录）。

> **实施记录（2026-11-28，阶段 4）**：默认值从 `config.SCHEDULE_HITL_POLICY`
> 改为固定的 `web_queue`，**偏离本文原稿**。理由：`SCHEDULE_HITL_POLICY` 是给
> 无人值守的调度器准备的（默认 `auto_approve`），对外接口如果也默认自动批准，
> critical 告警会在没有任何人工确认的情况下直接推送——等于把 HITL 关掉。
> 显式传 `auto_approve` 仍然允许，但必须是调用方的明确选择。

> **已决定（2026-11-28）**：请求体不含 `max_steps`。ReAct 上限是
> `agent/core.py` 的模块常量 `MAX_STEPS`，暴露成请求参数必须改 `agent/`，
> 与第 3 节非目标冲突。对外契约以实际能兑现的能力为准，`extra="forbid"`
> 会对未知字段返回 400。

响应头：

```
HTTP/1.1 202 Accepted
Location: /v1/runs/01JC4X8Q2M
X-Request-Id: 5f2c8a91
```

### 5.2 审批

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/v1/approvals` | 待决策列表（相当于 `/api/hitl/pending` 的对外版） |
| GET | `/v1/approvals/{token}` | 单个待决策详情（含告警、影响面、倒计时） |
| POST | `/v1/approvals/{token}` | 决策 |

```json
{ "decision": "approve", "alert_ids": [42], "reason": "确认调价" }
```

`alert_ids` 允许按告警粒度决策（沿用现有「拒 critical 不连坐同批 warning」的行为）；省略表示整批。

响应（200）：

```json
{ "token": "9f3a...", "decision": "approve", "status": "approved",
  "run_id": "01JC4X8Q2M", "run_status": "succeeded" }
```

> **实施记录（2026-11-28，阶段 3）**：`alert_ids` 给了的时候，批决策按
> `approve` 提交、只对列出的告警写 override——这是「不连坐」的唯一表达方式。
> 决策是**同步**的：`resume()` 要跑完 notify/report 才返回，所以 POST 的延迟
> 等于收尾耗时。重复决策 409，已过期 410，token 不存在或不在本进程队列 404。

### 5.3 产品与告警

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/v1/products` | 注册表（`active_only`） |
| POST | `/v1/products` | 注册 |
| DELETE | `/v1/products/{product_id}` | 停用（保留历史） |
| GET | `/v1/alerts` | 跨 run 检索（`days` / `severity` / `product_id`） |

> 含 `product_id` 的端点继续用 **query 参数**而非路径参数。`github:facebook/react` 里的 `/` 会被 uvicorn 预解码，路径参数不可靠——这是 `webapp/api.py` 已有的结论，不要在 `/v1` 里重犯。

> **实施记录（2026-11-28，阶段 4）**：停用落成
> `DELETE /v1/products?product_id=...`。本节表格里写的是 `{product_id}` 路径
> 参数，但本节末尾的硬约束说 product_id 一律走 query——两条冲突时以硬约束为准
> （`github:facebook/react` 含 `/`，路径参数不可靠）。`GET /v1/products` 默认
> `active_only=true`；`POST` 新建返 201、同 id 再提交视为更新返 200；
> `DELETE` 返回 `{"product_id", "active": false}`，保留历史行。`/v1/alerts`
> 结果上限沿用存储层的 200 条，没增加分页参数。

> **实施记录（2026-11-28，阶段 2）**：`/runs/{id}/report` 与 `/runs/{id}/alerts`
> 暂未实现。`reports` 与 `alerts` 两张表都没有 `run_id` 列，按 run 精确取数需要
> 迁移加列（v4），超出“只加 v3”的本期范围；用时间窗近似会取到别的 run 的产物，
> 所以不做。`RunOut._links` 的 `report` / `alerts` 先返回 `null`——宁可字段为空，
> 也不给客户端一个必然 404 的地址。

### 5.4 运维

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/livez` | 进程存活，恒 200，不碰 DB |
| GET | `/readyz` | DB 可达 + `schema_version` 已应用，否则 503 |
| GET | `/metrics` | 线程池占用、队列深度、HITL 待办数、最近 run |

`/livez` 与 `/readyz` 必须在 `/v1` 前缀之外——探针不该带 token。

---

## 6. 关键设计

### 6.1 幂等

请求头 `Idempotency-Key`（可选，但推荐调度器必带）。

- 同 key + 同 body → 返回**同一个 `run_id`**，HTTP 200（而非 202），`Location` 相同。
- 同 key + 不同 body → `409 INVALID_ARGUMENT`，附 `"idempotency key reused with different payload"`。
- 落库：`api_idempotency(key TEXT PRIMARY KEY, run_id TEXT NOT NULL, request_hash TEXT NOT NULL, created_at TEXT NOT NULL)`，TTL 24h，靠 `RUN_TTL_HOURS` 配置。
- 并发同 key：依赖 SQLite 单写者 + `INSERT ... ON CONFLICT DO NOTHING`，插入失败方回读已存在的 `run_id`。**不用进程内锁**，多 worker 下会失效。

> 为什么必须做：`scheduler/` 会因 misfire 补跑，`--schedule-now` 也可能与定时任务撞车。没有幂等，一次调度抖动就是一次重复巡检 + 一条重复告警。

> **实施记录（2026-11-28，阶段 3）**：并发裁决依赖 `api_idempotency` 的
> UNIQUE + 条件 UPSERT，输家短暂等待先到者落行后回读（不抢占）。若先到者在
> claim 之后、落行之前失败，键会被丢弃并重试一次——否则这个 key 会在 24h 内
> 一直指向一个不存在的 run。过期键靠 `created_at` 比较就地顶替，另有
> `purge_expired_idempotency()` 在每次提交时顺手清理。

### 6.2 HITL

复用 `hitl_pending` 与 `PendingRegistry`，只换入口：

| 环节 | 现在 | 改后 |
|---|---|---|
| 等待决策 | 页面轮询 `/api/hitl/pending` / CLI `input()` | `GET /v1/approvals` 或 SSE `hitl` 事件 |
| 提交决策 | `POST /api/{token}/decision` / stdin | `POST /v1/approvals/{token}` |
| 超时 | `PendingRegistry.start_timeout_loop()` | 不变，仍按 `SCHEDULE_HITL_POLICY` |
| 留痕 | `alert_decisions` 表 | 不变，`decided_by` 记 `api` |

`decided_by` 新增取值 `api`，与现有 `web` / `cli` / `timeout` 并列。这是**唯一**需要改 `alert_decisions` 语义的地方，且是加值不是改值。

**恢复语义不变**：进程重启后 `registry.restore_from_db()` 按 `hitl_pending.thread_id` 找回 checkpoint，重算 deadline，超时自动拒绝。API 层不重复实现这套逻辑。

### 6.3 SSE 事件

```
event: status
data: {"run_id":"01J...","status":"running","at":"2026-11-28T15:30:02"}

event: tool_call
data: {"tool":"collect_metric","args":{...},"at":"..."}

event: alert
data: {"alert_id":42,"severity":"critical","product_id":"...","detail":"..."}

event: hitl
data: {"token":"9f3a...","expires_at":"...","pending_alerts":2}

event: done
data: {"status":"succeeded","report_id":"...","metrics":{...}}

event: error
data: {"code":"INTERNAL","message":"...","request_id":"..."}
```

**降级路径（必须预留）**：现有 agent 是同步跑完整张图，LangGraph 是否给出细粒度中间事件取决于图的 `stream_mode`。若阶段 2 验证发现拿不到 `tool_call` 粒度：

- SSE 退化为只推 `status` / `hitl` / `done` / `error`（粗粒度但语义完整）；
- `tool_call` 改为可选，由客户端轮询 `GET /v1/runs/{id}` 补齐；
- 在本文档追加一节记录降级原因，**不要假装支持**。

`Last-Event-ID` 支持重连续播：事件按 `run_id` + 递增序号缓存最近 100 条，超窗则从当前状态重发一条 `status`。

> **实施记录（2026-11-28，阶段 2）**：按上述降级路径落地。
> `api/sse.py` 只推 `status` / `hitl` / `done` / `error`；`tool_call` 级事件未实现
> ——现有 agent 用 `graph.invoke` 一次跑完整张图，拿不到 LangGraph 的 custom
> stream，改执行模型的风险高于收益。需要工具调用细节的客户端轮询
> `GET /v1/runs/{run_id}` 补齐。这不是“暂未测到”，是**确定不做**。

### 6.4 错误封套与错误码

统一响应体（4xx/5xx）：

```json
{
  "error": {
    "code": "PRODUCT_NOT_FOUND",
    "message": "产品不存在: github:foo/bar",
    "request_id": "5f2c8a91",
    "details": { "product_id": "github:foo/bar" }
  }
}
```

| code | HTTP | 触发条件 |
|---|---|---|
| `INVALID_ARGUMENT` | 400 | Pydantic 校验失败、幂等键冲突 |
| `UNAUTHORIZED` | 401 | 缺失或错误的 API Key |
| `PRODUCT_NOT_FOUND` | 404 | `product_id` 未注册 |
| `RUN_NOT_FOUND` | 404 | `run_id` 不存在或超出 TTL |
| `REPORT_NOT_FOUND` | 404 | 该 run 尚未产出报告 |
| `RUN_NOT_CANCELLABLE` | 409 | run 已终态 |
| `APPROVAL_NOT_FOUND` | 404 | 审批 token 不存在，或不在本进程队列 |
| `APPROVAL_ALREADY_DECIDED` | 409 | 重复决策 |
| `APPROVAL_EXPIRED` | 410 | token 已过期 |
| `RATE_LIMITED` | 429 | 触发限流，带 `Retry-After` |
| `QUEUE_FULL` | 429 | 线程池饱和，带 `Retry-After` |
| `INTERNAL` | 500 | 兜底，不回内部路径与堆栈 |

实现方式：`api/errors.py` 定义 `ApiError(code, message, status, details)` 与 `register_exception_handlers(app)`，路由里 `raise ApiError(...)`，不写 `HTTPException("中文字符串")`。

### 6.5 鉴权

| 项 | 决定 |
|---|---|
| 默认值 | `API_AUTH_ENABLED` **默认 `True`**——与 `WEB_AUTH_ENABLED` 默认 `False` 相反，理由见下 |
| 传递方式 | `X-API-Key: <key>` 或 `Authorization: Bearer <key>` |
| 存储 | `API_KEYS` 逗号分隔多 key，只认证不区分身份（单机语义） |
| 比较 | `hmac.compare_digest`，逐个比较不短路 |
| 免鉴权 | `/livez`、`/readyz`、`/openapi.json`、`/docs` |

`WEB_AUTH_ENABLED` 默认关闭是因为它绑 `127.0.0.1`、面向本机浏览器；`/v1` 的定位是**给外部调用**，默认关闭等于默认裸奔。两者默认值相反不是不一致，是场景不同——这一条要写进 `config.py` 的注释里。

多 key 不做 owner 映射，不做租户隔离：本项目的数据模型（`products` / `alerts` / `raw_data`）没有 tenant 维度，硬加会污染存储层。

> **实施记录（2026-11-28，阶段 4）**：守卫实现为 FastAPI 依赖，在
> `create_app` 里统一挂到四个 `/v1` router 上，所以探针与 `/docs` 天然不过鉴权、
> 也不进限流窗口。没配 `API_KEYS` 时**失败关闭**：一律 401 且消息里点明原因；
> 要匿名访问必须显式 `API_AUTH_ENABLED=0`。限流阈值
> `API_RATE_LIMIT_PER_MINUTE`（默认 120 次/分钟/客户端 IP），复用
> `service/rate_limit.py` 的 `RateLimiter`——该类从 `webapp/security.py` 提出，
> 两个应用共用一份实现（`api/` 不能反向 import `webapp/`）。

---

## 7. 目录结构与分层

```
api/                      新增 · 传输层（只做协议转换，不含业务）
  app.py                  create_app() 工厂，uvicorn --factory 可直接加载
  deps.py                 鉴权、request_id、幂等键解析
  errors.py               ApiError + 错误码枚举 + exception handlers
  schemas.py              Pydantic 请求/响应模型
  sse.py                  事件流与 Last-Event-ID
  routers/
    runs.py  approvals.py  products.py  alerts.py  ops.py

service/                  新增 · 应用服务层（编排，可被 api 与 webapp 共用）
  run_service.py          submit / get / list / cancel，包 TaskRunner
  approval_service.py     包 PendingRegistry
  product_service.py      包 tools/registry
  jobstore.py             run 定义持久化 + 幂等键 + cancel 标记

webapp/                   保留 · 改为薄壳
  api.py                  内部改为调用 service/，路径与响应体完全不变
  hitl.py                 TaskRunner / PendingRegistry 迁出，只留注入
```

分层纪律：

- `api/` **不 import** `tools/` `storage/` `scheduler/`，只能 import `service/`。这条可以用一条测试守住（`test_api_layer_boundary.py` 扫 `api/` 的 import）。
- `service/` 可以 import 下层，也可以被 `webapp/` 调用。
- `webapp/` 不再直接操作 `TaskRunner`。

---

## 8. 数据变更（迁移 v3）

只加列和加表，不改不删。走 `storage/database.py` 现有编号迁移。

```sql
-- agent_runs 加列
ALTER TABLE agent_runs ADD COLUMN source TEXT NOT NULL DEFAULT 'cli';   -- cli|web|api|scheduler
ALTER TABLE agent_runs ADD COLUMN cancel_requested_at TEXT;             -- 非空表示收到取消
ALTER TABLE agent_runs ADD COLUMN idempotency_key TEXT;

-- 幂等表（TTL 由 cleanup 任务清理）
CREATE TABLE IF NOT EXISTS api_idempotency (
    key TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_api_idempotency_created ON api_idempotency(created_at);

-- status 新增取值 cancelled（TEXT 列，无需 DDL，只需文档与 CHECK 语义同步）
```

`_migrate` 的 `steps` 追加 `(3, self._migrate_v3_api_columns)`，`schema_version` 升到 3。

**为什么 `cancel` 不直接 kill 线程**：Python 线程无法安全中断。正确做法是置 `cancel_requested_at`，由 agent 图在下一个工具调用边界检查并 `return`，状态写 `cancelled`。这与 `core/cancellation.py` 的令牌思路一致（RAG 项目验证过），比强杀可靠。取消是**协作式**的，`POST /cancel` 返回 202 而非 200 就是这个原因。

> **实施记录（2026-11-28，阶段 2）**：三种来源状态分别处理。
> `queued`：单条 SQL 直接把 `created` 落成 `cancelled`（没有副作用）；
> `running`：只置标记，由 `cancel_check` 在每次 ReAct 迭代前判定；
> `waiting_hitl`：**不 resume 图**（取消就是不再继续），而是关闭 `hitl_pending`
> 待决策项（`decided_by='api'`）并把 run 置 `cancelled`——否则超时循环会把它
> resume 成 `rejected`，覆盖终态。`Agent.resume()` 另有一道保护：状态已是
> `cancelled` 时不改写，避免取消与超时并发时被翻回去。

---

## 9. 分阶段实施

每阶段结束跑一次全量 `pytest`，有回归先修再继续。阶段之间停下来确认。

### 阶段 1 · 契约与骨架（约 1.5 天）

- 建 `api/` + `service/` 目录
- `errors.py`：错误码枚举 + handler + `ApiError`
- `schemas.py`：run / approval / product / alert 全部模型
- `jobstore.py`：迁移 v3 + 幂等表读写
- 先只接 `/livez`、`/readyz`

**验收**：`pytest` 全绿；`/openapi.json` 含新路径；`/readyz` 在 DB 不可达时返 503。

### 阶段 2 · 作业模型（约 2 天，最脏的活）

- `TaskRunner` / `PendingRegistry` 从 `webapp/hitl.py` 迁到 `service/`
- `POST /v1/runs`（202 + `Location`）、`GET /v1/runs/{id}`、`list`、`cancel`
- SSE `/events`（含降级判断）
- `jobstore` 覆盖 run 全生命周期

**验收**：CLI 与 webapp 现有路径不回归；新接口能提交并查到 `succeeded`；跑批中途 kill 后重启仍可查。

### 阶段 3 · HITL 与幂等（约 2 天）

- `GET/POST /v1/approvals`
- `Idempotency-Key` 生效，`ON CONFLICT` 处理并发
- `decided_by='api'`

**验收**：无 stdin 全链路（提交 → `waiting_hitl` → approve → `succeeded`）；同 key 并发 2 次只产生 1 个 run。

### 阶段 4 · 收尾（约 1.5 天）

- `products` / `alerts` 路由
- `webapp/api.py` 改调 `service/`
- `API_AUTH_ENABLED` 默认 `True` + `RateLimiter` 复用
- `Dockerfile` + `docker-compose.yml`
- OpenAPI 快照测试
- 同步更新 `AGENTS.md`、`docs/project-overview.md` 的完成度与限制

**验收**：见第 11 节。

**合计 6–9 人天**（不含前端改动）。

---

## 10. 备份、回滚与提交纪律

**这一节在动手前必须先做完。**

### 10.1 先看清工作区现状

```bash
cd <repo>
git status --short
git log --oneline -5
```

已知情况（见 project-overview「仓库卫生」）：`AGENTS.md`、`docs/project-overview.md`、`docs/optimization-plan.md` 及历史阶段文件**尚未入库**，41 个 `.claude` 缓存文件**仍在被跟踪**。所以 `git status` 一定是脏的，这不是你改坏的。

**不要顺手清理 git 历史、不要 `git rm --cached`、不要改写 commit。** 这些都需要单独确认，不在本次任务范围内。

### 10.2 双保险备份

**保险一 · git 分支**

```bash
# 把当前状态原样打一个基线提交（含未入库文件），确保任何时刻都能回到原点
git add -A
git commit -m "chore: pre-api-refactor snapshot"

# 开改造分支
git checkout -b feat/service-api
```

如果不想产生这个 snapshot commit，改用 `git stash push -u -m "pre-api-refactor"`，但**要先确认 stash 列表为空**，避免和旧 stash 混淆。

**保险二 · 目录快照（不依赖 git）**

```bash
robocopy "<repo>" "<backup-root>\competitor-monitor-<date>-pre-api" /E /XD .venv __pycache__ .pytest_cache .pytest-tmp-codex .ruff_cache /XF *.pyc /R:1 /W:1 /NFL /NDL
```

排除项说明：

| 排除 | 理由 |
|---|---|
| `.venv` | 体积大、可重建 |
| `__pycache__` / `.pytest_cache` / `.ruff_cache` | 缓存，无价值 |
| `.pytest-tmp-codex` | 临时目录，且当前无读取权限 |

**不排除 `data/`**——`data/monitor.db` 含历史巡检数据，迁移 v3 会改 schema，必须有快照。`.env` 也保留（含 key，快照目录不要提交到任何远端）。

验证快照可用：

```bash
ls "<backup-root>\competitor-monitor-<date>-pre-api"
test -f "<backup-root>\competitor-monitor-<date>-pre-api\storage\database.py" && echo "snapshot ok"
```

> 备份落在项目目录之外的独立备份位置（如 `<backup-root>`），不要放 C 盘，也不要放项目内部（会被下一次 `robocopy /E` 递归复制进去）。

### 10.3 增量提交节奏

每个阶段结束提交一次，commit message 用 `feat(api): ...` / `refactor(service): ...`：

```
阶段 1  feat(api): add error envelope, schemas and v3 migration
阶段 2  refactor(service): move TaskRunner out of webapp
阶段 2  feat(api): async run submission with SSE events
阶段 3  feat(api): idempotency key and HTTP HITL decisions
阶段 4  chore(api): dockerfile, openapi snapshot, docs sync
```

单次 commit 控制在 400 行以内。阶段 2 若一次改不完 `webapp/hitl.py` 与 `webapp/api.py`，拆成"先迁出、再接路由"两次提交——**中间态必须可跑通测试**，不允许留半截。

### 10.4 回滚路径

| 场景 | 操作 |
|---|---|
| 单个 commit 有问题 | `git revert <sha>`（优先，保留历史） |
| 阶段 2 改崩了，想回阶段 1 | `git reset --hard <阶段1的sha>`（确认无用改动后再执行） |
| 整个改造放弃 | `git checkout main && git branch -D feat/service-api`，再从目录快照恢复 `data/` |
| 数据库被迁移改坏 | 从快照恢复 `data/monitor.db`，删掉 `api/`、`service/`，`schema_version` 回到 2 |

数据库回滚要特别说明：迁移 v3 只加列，旧代码读新库不会崩（多出的列被忽略）。所以**代码回滚不必回滚数据库**，这是刻意选择"只加列"的原因。

### 10.5 收尾清理

- 快照目录保留到改造验收通过后再删；删除前先确认 `git log` 里五个阶段 commit 都在
- 临时文件只放 `tmp/`，用完即删
- 不新增 `.env` 之外的真实密钥；`API_KEYS` 示例写 `.env.example` 的占位符

---

## 11. 验证清单

交付前逐条跑，缺一条不算完成。

1. `python -m pytest` 全绿，原有 346 项一项不减。
2. `python main.py --serve` 仍能起管理台，六个页面功能不变。
3. `ruff check --select E9,F63,F7,F82 agent collectors storage tools webapp scheduler api service` 干净。
4. OpenAPI 快照：`/openapi.json` 与 `tests/fixtures/openapi.json` 一致（新增接口需显式更新快照，不允许静默漂移）。
5. 幂等：同 `Idempotency-Key` 并发提交 2 次 → 1 个 `run_id`，`agent_runs` 只有 1 条。
6. 无 stdin 的 HITL：`hitl_policy=web_queue` → 轮询到 `waiting_hitl` → `POST /v1/approvals/{token}` approve → `succeeded`，`alert_decisions.decided_by='api'`。
7. 错误码：不存在的 product → 404 `PRODUCT_NOT_FOUND`；重复决策 → 409 `APPROVAL_ALREADY_DECIDED`；已终态 cancel → 409 `RUN_NOT_CANCELLABLE`。
8. 重启恢复：跑到一半 `kill` 进程 → 重启后 `GET /v1/runs/{id}` 状态正确，`waiting_hitl` 仍可决策。
9. 并发隔离：20 个 run 同时开 SSE，事件不串台，断开重连能续播。
10. 鉴权：无 key 访问 `/v1/runs` → 401；`/livez` `/readyz` 无 key 可访问。
11. `docker compose up` 一条命令起服务，`curl localhost:8080/readyz` 返 `ok`。
12. 分层纪律：`api/` 不出现 `from tools` / `from storage` / `from scheduler`。

---

## 12. 交付物

| 文件 | 状态 |
|---|---|
| `api/`（含 routers） | 新增 |
| `service/`（含 jobstore） | 新增 |
| `Dockerfile`、`docker-compose.yml` | 新增 |
| `tests/test_api_runs.py`、`test_api_approvals.py`、`test_api_idempotency.py`、`test_api_errors.py`、`test_api_layer_boundary.py` | 新增 |
| `tests/fixtures/openapi.json` | 新增 |
| `webapp/api.py`、`webapp/hitl.py` | 改（降级为兼容层） |
| `storage/database.py` | 改（迁移 v3） |
| `config.py`、`.env.example` | 改（`API_AUTH_ENABLED` / `API_KEYS` / `API_RATE_LIMIT_PER_MINUTE` / `RUN_TTL_HOURS`） |
| `AGENTS.md`、`docs/project-overview.md` | 改（完成度与限制同步） |

---

## 13. 待定问题

实施前需要拍板，或实施中验证后回填：

1. **SSE 事件粒度**：LangGraph 当前图的 `stream_mode` 能否给出 `tool_call` 级事件？拿不到就走第 6.3 节的降级路径，并在本文档补记。
2. **`GET /v1/runs` 的分页**：先只做 `limit`（默认 20，上限 200），不做 cursor。数据量不足以支撑游标分页。
3. **报告格式**：`format=json` 是否复用 `tools/report.py` 现有结构，还是另造一层对外 schema？倾向前者，避免双份定义。
4. **`/metrics` 格式**：先给 JSON，不上 Prometheus 文本格式——单机项目没有抓取端，上了也是摆设。
5. **取消的检查点**：`cancel_requested_at` 在 agent 图的哪个节点检查？建议在 `fetch_analyze` 的每次工具调用前，与 `MAX_STEPS` 判断合并。
