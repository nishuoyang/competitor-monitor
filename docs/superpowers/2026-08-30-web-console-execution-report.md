# Web 管理台执行报告（子代理编排实录）

日期：2026-08-30
关联：规格 `docs/superpowers/specs/2026-08-30-web-console-design.md`、计划 `docs/superpowers/plans/2026-08-30-web-console.md`

## 1. 概述

用 **子代理驱动开发**（subagent-driven development）完成 Web 管理台：1 个指挥（主会话）+ 8 个执行子代理。每个子代理严格按计划文档的对应任务章节实施，任务间由指挥者验证（跑测试 + 审视 diff）后放行下一个。最终 **101 passed, 3 deselected（网络测试）**，`python main.py --serve` 实机冒烟通过（启动/优雅退出/端口释放）。

## 2. 如何指挥子代理（编排方法）

### 2.1 流程铁律

1. **计划先行**：brainstorming（含浏览器视觉原型确认布局）→ 设计规格（用户逐节批准）→ writing-plans 出 8 任务详细计划（每步含完整代码、命令、预期输出）。子代理没有发挥空间，也没有自由裁量——计划即契约。
2. **每任务一个子代理**：8 个任务 → 8 个 general-purpose 子代理。有依赖链（2←1，4←3-2，6←4-5，7←3-4），因此**顺序执行**，从不并行改同一工作树。
3. **提示词模板**（每个子代理的派单内容固定五要素）：
   - 位置：计划文档路径 + 任务章节号
   - 执行：严格按步骤（**代码从计划复制，不要自行发挥**）
   - 门禁：先写测试确认红，再实现确认绿（TDD 红绿循环保留在计划里）
   - 约束：只允许改列出的文件；**不 git commit**（用户规则，由指挥者统一处理）；不跑无关命令
   - 报告：改了哪些文件、测试结果、任何偏离计划之处必须说明原因
4. **逐单复核**：子代理返回后，指挥者亲自复核——跑计划中指定的测试命令确认输出、`git diff --stat` 确认文件范围没有越界。复核通过才派下一个。
5. **问题分类处理**（子代理反馈的问题按三类分流）：
   - **环境适配**（starlette 1.6 签名变更、Windows SIGBREAK 退出码）→ 子代理按新环境最小适配，指挥者复核合理性后接受
   - **计划笔误**（`upsert_product` 参数顺序、pytest argv 污染、`object()` 缺属性、lifespan 导入名不一致、占位类不可启动）→ 子代理当场修正并说明，指挥者确认修正方向与意图一致
   - **既有缺陷**（`test_baseline` 硬编码日期已滑出 30 天窗口）→ 不属于本任务范围，由指挥者本人接手修复（不打断子代理节奏），并向用户说明

### 2.2 为什么这样编排

| 决策 | 理由 |
| --- | --- |
| 每个子代理只读计划章节 + 精确文件清单 | 避免子代理探索性发挥破坏已批准的设计；计划 = 单一事实源 |
| 不并行、不 worktree 隔离 | 任务共享同一批文件（webapp/、tests/），串行避免合并成本 |
| 子代理不 commit | 提交权收归指挥者，保证用户 git 规则（先展示摘要）不被绕过 |
| 断连恢复 | 子代理 8 中途 API 断连：指挥者检查其已完成部分（README 已改），剩余小量文档改动由指挥者直接补完，不重启代理 |

## 3. 每个子代理干了什么

### 子代理 1（a6a242ae）— 任务 1：依赖与配置

- 产出：`config.py` 追加 WEB_HOST/WEB_PORT/HITL_TIMEOUT_MINUTES；`requirements.txt` 追加 fastapi/uvicorn；pip 安装（fastapi 0.141.1 / uvicorn 0.52.4）
- 发现：既有测试 `test_detect_outliers_spot_spike` 失败——硬编码 2026-07-20~08-07 日期，今天（08-30）的 30 天窗口只覆盖其中 6 个点，Isolation Forest 需要 ≥10 点 → `fitted=False`。子代理用 `git stash` 验证与本次改动无关（纯时间炸弹）。
- 处置：指挥者将 `test_baseline.py` 两个日期敏感测试（spot_spike、predict_trend_down）改为相对日期，全量回归恢复 76 passed。

### 子代理 2（ae5387a4）— 任务 2：FastAPI 骨架

- 产出：`webapp/__init__.py`、`app.py`（create_app + lifespan）、`pages.py`（4 页面路由）、5 个 Jinja2 模板（base/dashboard/products/alerts/notifications）、`static/.gitkeep`、占位 `hitl.py`/`api.py`、`tests/test_webapp.py`
- 发现并适配：环境装到 **starlette 1.6.0**，`TemplateResponse` 签名已改为 `(request, name, context)`，计划中的旧签名直接 TypeError——按新签名实现（测试验证渲染正常）。
- 修正计划缺陷：计划的任务 2 占位 `hitl.py` 只有空类，但 `create_app` 调用 `PendingRegistry(timeout_minutes=...)` 会 TypeError——补了最小可启动占位（任务 3 全文替换）。

### 子代理 3（a9964d43）— 任务 3：HITL 桥接核心

- 产出：`webapp/hitl.py` 全文实现——`PendingRun` dataclass、`PendingRegistry`（add/pop/list_pending/expire_overdue/start_timeout_loop）、`TaskRunner`（线程池 + running 计数 + 每巡检独立 Agent 实例）；`tests/test_hitl.py` 5 用例
- 与计划逐字一致，零偏离；红绿循环符合预期（占位 → 5 FAIL → 实现 → 5 PASS）。

### 子代理 4（a73d4b29）— 任务 4：数据查询与全部 API

- 产出：`storage/database.py` +3 方法（`query_alerts` 带 notifications 关联 / `query_notifications` / `query_notifications_for_alert`）；`scheduler/job.py` 抽出 `build_check_task`（CLI/Web 共用，`run_daily_check` 行为不变）；`webapp/api.py` 全文实现 **14 个端点**（overview、products 列表/注册/暂停/恢复/检查、check-all、series、hitl pending/decision、alerts、notifications）；tests +14 用例
- 全量回归 95 passed，零回归。唯一备注：计划代码中一处未使用的 import 按指示保留（无害）。

### 子代理 5（afb907ab）— 任务 5：前端资源

- 产出：ECharts 5.5.1 下载到 `static/vendor/echarts.min.js`（1,007KB，本地 vendor 防 CDN 劫持）；`app.css`（深色侧边栏 + 浅色主区）、`app.js`（api 封装/转义/时间格式化/pendingHtml/decideHitl/pollHitl）、`dashboard.js`（KPI + ECharts 多产品总览 + 巡检全部按钮）、`products.js`（列表/注册表单/详情展开曲线+基线虚线）、`alerts.js`（筛选 + 待确认区）、`notifications.js`；5 个 JS 全部过 node 语法检查
- 说明：计划预期的新测试先红后绿未发生（模板已在任务 2 就含断言元素），测试仍保留作回归守卫。

### 子代理 6（a5614197）— 任务 6：`--serve` 与调度器接入

- 产出：`webapp/scheduler_web.py`（`build_web_scheduler`：BackgroundScheduler + CronTrigger + 经 `runner.submit_check` 异步提交；无 active 产品也启动）+ `start_scheduler` 别名（lifespan 导入名）；`main.py` 加 `--serve`（API key 检查 + create_app + uvicorn.run）；tests +2
- **实机冒烟**：`python main.py --serve` 启动打印完整、APScheduler 注册 1 个 job、中断后优雅关闭（Shutting down → Application shutdown complete → Scheduler shut down）、端口释放、无残留线程。
- 发现：Windows 下 `--serve` 进程退出码 3——经对照实验证实为 **stock uvicorn 在 Windows 的 SIGBREAK 行为**（裸 `uvicorn.run()` 同样复现），非本仓库缺陷。
- 修正计划 3 处测试笔误：`upsert_product` 参数顺序（args 是第 3 参）、`parse_args` 测试需重置 `sys.argv`（pytest 会注入自身参数）、`object()` 需换成带 `submit_check` 的 SimpleNamespace。

### 子代理 7（a7dedc15）— 任务 7：端到端 HITL 测试

- 产出：`tests/test_webapp.py` +3 全链路用例——approve（alerts 入库 + console fallback 通知落库 + eval 记录 + 队列清空）、reject（告警入库不通知 + 重复决策 404）、超时（`expire_overdue(now=+60min)` 自动拒绝）
- 复用现有 fake-LLM 模式（`build_agent`）跑**真实 langgraph 图**，零网络零 API 成本。首跑即全 PASS，**未改任何 prod 代码**。连续 3 轮验证稳定。

### 子代理 8（a9ad3ae7）— 任务 8：文档（中途断连，指挥者接手）

- 子代理完成：README「🚀 使用」追加 `python main.py --serve`；核对完毕三份文档结构（随后 API 断连）。
- 指挥者接手补完：README 项目结构树加 `webapp/`；`docs/usage-guide.md` 新增「5. Web 管理台（浏览器操作，可选）」章节（四页职责表、HITL 网页确认、超时自动 reject、仅本机访问提示）+ 章节 5-8 顺延为 6-9；`CLAUDE.md` 架构节追加 Web 管理台进程模型段落。

## 4. 最终验证

- `python -m pytest -q`：**101 passed, 3 deselected**（deselected 为既有 `-m "not network"` 配置）
- `python main.py --serve`：启动 → 四页 HTML 渲染（TestClient 断言）→ 调度器注册 job → Ctrl+C 优雅退出
- CLI 原有用法回归：`--check`/`--schedule` 路径未改动（仅 `run_daily_check` 内任务消息构造改为调用抽取出的 `build_check_task`，行为不变）

## 5. 教训与后续注意

- **计划必须与"安装出来的最新依赖"自洽**：starlette 1.x 是新破坏面，未来升级应固定 `starlette<1` 或同步改模板签名（子代理 2 的适配备注已写入代码注释）。
- **测试里的日期不要硬编码**：本次 2 个既有测试因此成为时间炸弹（今天挂 1 个，几天后预测趋势测试也会挂），已全部改为相对日期。
- **Windows 信号处理**：`--serve` 退出码 3 属 uvicorn 已知行为，如需纯 0 退出可在 main.py 包装，暂不处理。
- 规格 3 处偏差（product_id 走 query 参数 / 重复决策 404 / 调度器统一经 TaskRunner）已记录在计划头部，如后续有人对照规格实现需先知悉。
