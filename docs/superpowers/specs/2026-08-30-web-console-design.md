# Web 管理台设计规格（web-console）

日期：2026-08-30
状态：已通过头脑风暴审批

## 1. 目标与范围

给竞品监控 Agent 加一个**本机 Web 管理台**，让浏览器成为日常操作入口：

- 看：概览 KPI、产品指标历史曲线、告警列表、通知记录
- 管：注册/暂停/恢复产品、手动触发巡检（单产品或全部）
- 批：critical 告警的 HITL 确认（approve/reject）在浏览器完成，替代 CLI 阻塞式提问

**非目标（YAGNI）**：无登录鉴权（仅绑定 127.0.0.1）；无设置页；不做产品硬删除（暂停即可）；不做多用户/团队协作；不改 agent 图结构与 CLI 既有参数。

## 2. 架构总览

单一进程模型：`python main.py --serve` 同时启动 FastAPI 服务 + APScheduler 后台调度 + 巡检线程池。

```
python main.py --serve
  ├── FastAPI (uvicorn, workers=1, 127.0.0.1:8000)
  │     ├── pages: GET / /products /alerts /notifications   (Jinja2 服务端渲染)
  │     └── api:   /api/* (JSON, 全部走 tools/ + storage/ 既有的确定性函数)
  ├── APScheduler BackgroundScheduler (原 --schedule 的 Blocking 版；每日 cron 同配置)
  └── ThreadPoolExecutor(4) + PendingRegistry (HITL 桥接)
```

- **不新增数据表**：所有页面数据来自现有 6 张表（raw_data / baselines / alerts / eval_runs / monitored_products / notification_logs）。
- SQLite 单连接 + 锁模型不动；langgraph 节点线程问题沿用既有 SqliteSaver 独立连接方案。
- CLI 原有参数（--repo/--check/--register/--schedule 等)全部保留，行为不变。

## 3. 目录结构（新增）

```
webapp/
├── __init__.py
├── app.py            # create_app(): FastAPI 实例、模板/静态挂载、路由注册
├── pages.py          # 4 个页面路由（HTML）
├── api.py            # /api/* JSON 路由
├── hitl.py           # PendingRegistry + 巡检执行器（线程安全）
├── scheduler_web.py  # --serve 模式的调度器启动与 web 巡检任务
├── templates/
│   ├── base.html     # 侧边栏布局（概览/产品/告警/通知）
│   ├── dashboard.html / products.html / alerts.html / notifications.html
└── static/
    ├── app.css       # 手写轻量样式（深色侧边栏 + 浅色主区，无 UI 框架）
    ├── app.js        # fetch 封装、pending 轮询、ECharts 初始化
    └── vendor/echarts.min.js   # 本地 vendor（避免 CDN 被 Steam++ 之类劫持）
```

## 4. HITL 桥接（核心设计）

### 4.1 背景

`Agent.resume()` 依赖实例的 `_last_message` 计算 thread_id，多个 run 并发会互相覆盖。因此**每次巡检必须新建独立 `Agent` 实例**（独立 graph + checkpointer），实例只服务一次 run。

### 4.2 巡检执行流

```
触发（手动按钮 / 调度器 cron）
  → hitl.execute_check(task_message)
    ├── 新建 Agent 实例 → agent.run(task_message)
    ├── 无 critical 中断：run 自然完成（notify/report 已执行），结束
    └── 返回 pending_alerts（critical 到 confirm 节点中断）：
          registry.add(token, agent, task_message, pending_alerts, deadline=now+30min)
  → UI 轮询 GET /api/hitl/pending 展示待确认
  → POST /api/hitl/{token}/decision {approve|reject}
        → registry.pop(token)（幂等：重复决策返回 409）
        → agent.resume(approve)  → notify/report 节点继续 → eval_runs 记录
```

### 4.3 超时自动拒绝

- daemon 轮询线程每 30s 扫描 registry，过期（默认 `HITL_TIMEOUT_MINUTES=30`，config 可调，测试可注入短值）的 pending 自动 `resume(False)` 并移除，等价 CLI 的 auto-reject。
- 进程重启：内存 registry 丢失，重启前的 pending 无法续批（视为拒绝；agent 侧 eval 记录已入库）。可接受——checkpoint 仍在 DB，thread 处于中断态，不会再次被误恢复（thread_id 由消息哈希决定，新 run 不再重复该消息）。

### 4.4 调度器一致性

- `scheduler/job.py` 的 `run_daily_check(product)` 增加可选参数 `on_pending` 回调：传入（web 模式）时 critical 进 HITL 队列；不传（CLI `--schedule`）保持现有行为不变。
- `--serve` 模式下调度器产生的 critical 告警同样走浏览器确认，与手动触发一致。

注意：现有 CLI `--schedule` 下 `run_daily_check` 丢弃 pending（critical 告警已入库但不推送），本次**不修**，仅文档标注。

## 5. API 清单

| 方法+路径 | 用途 | 说明 |
| --- | --- | --- |
| GET /api/overview | 概览数据 | KPI：活跃产品数、今日告警数（alerts.created_at 为当天）、待确认数、通知成功率(7d)；最近告警 10 条；`running` = 已提交未完成的巡检数 |
| GET /api/products | 产品列表 | 复用 `list_products(active_only=False)`，附最近观测时间与最近告警 |
| POST /api/products | 注册产品 | 走 `register_product`；source 枚举校验（github/ecommerce_demo/ecommerce_http/appstore）；ValueError → 400 |
| POST /api/products/{pid}/pause | 暂停 | `unregister_product`（保留历史） |
| POST /api/products/{pid}/resume | 恢复 | 用注册参数 upsert 置 active=1 |
| POST /api/products/{pid}/check | 触发单产品巡检 | 异步；立即返回 202 |
| POST /api/check-all | 触发全部 active 产品 | 异步；立即返回 202 |
| GET /api/hitl/pending | 待确认列表 | 含每条告警的 product/severity/detail/escalated |
| POST /api/hitl/{token}/decision | approve/reject | 重复决策 409；未知 token 404 |
| GET /api/products/{pid}/series?days=30 | 指标历史序列 | raw_data 值 + 30 天基线值，供 ECharts |
| GET /api/alerts?days=7&severity=&product_id= | 告警列表 | alerts 表 + 每条的 notification 状态 |
| GET /api/notifications?days=7 | 通知记录 | notification_logs 列表 + 成功率汇总 |

## 6. 页面构成

- **概览**（已获批准的线框）：KPI 行（活跃产品/今日告警/待确认/通知成功率 7d）+ 「⚡ 立即巡检全部」+ 待确认横幅（approve/reject 内嵌按钮，批准即推送飞书/钉钉）+ ECharts 多产品指标总览 + 最近告警表。
- **产品**：列表（状态/源/指标/操作：⚡巡检/暂停+恢复/详情）+ 注册表单（product_id/source 下拉/metric/args JSON，非空与 JSON 校验）+ 详情区（30 天曲线+基线虚线+最近告警+立即巡检）。
- **告警**：待确认区置顶 + 筛选（severity/时间/产品）+ 列表（时间/产品/类型/级别/详情）。
- **通知**：成功率卡片（总量/按通道）+ 记录表（时间/产品/通道/结果/消息）。

ECharts 5 本地 vendor（`static/vendor/echarts.min.js`），不依赖 CDN（规避本机 Steam++ 劫持 HTTPS 的风险）。

## 7. 配置变更

`config.py` 新增（均带环境变量与默认值）：

- `WEB_HOST`（默认 `127.0.0.1`，**不做** 0.0.0.0 支持入口）
- `WEB_PORT`（默认 `8000`）
- `HITL_TIMEOUT_MINUTES`（默认 `30`）

`main.py` 新增 `--serve` 参数。`requirements.txt` 新增 `fastapi` + `uvicorn`（模板走现有 Jinja2）。

## 8. 错误处理

- API 参数/校验错误 → 400 + 中文 detail（复用 tools 层 ValueError 文案）。
- 未知产品/token → 404。
- 巡检运行异常：Agent.run 失败路径已由 eval_runs(success=0) 记录；UI 通过概览"运行中"计数与告警页观察结果，不阻塞。
- 通知失败：沿用 notification_logs 审计 + console fallback，通知页红色展示失败行。
- 注册/暂停等写操作与 UI 立即刷新以响应为准（乐观 UI 不引入）。

## 9. 测试计划

- 新增 `tests/test_webapp.py`（FastAPI TestClient + 临时 DB fixture + 复用现有 fake-LLM 模式，零 API 成本）：
  - overview/products/alerts/notifications API 结构断言
  - 注册→列表→暂停→恢复闭环
  - 触发巡检 → pending 出现 → approve → 通知（console fallback）→ 告警页可见
  - reject 路径；重复决策 409；未知 token 404
  - 超时自动拒绝（注入极短超时）
- 全量 `pytest` 66 项现有测试不回归。
- 手动冒烟：`python main.py --serve` 起服务，浏览器走一遍 4 页与一次巡检闭环。

## 10. 交付顺序（供实现计划引用）

1. config + requirements + main.py --serve 骨架（服务能起、页面骨架渲染）
2. webapp/hitl.py（PendingRegistry + execute_check + 超时线程）
3. api.py 全部端点 + 页面模板/静态资源
4. scheduler_web.py（调度器接入 web HITL）
5. tests/test_webapp.py + 全量回归 + 冒烟
6. docs（usage-guide.md / README 更新 --serve 用法）
