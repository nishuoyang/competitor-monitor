# Web 管理台实现计划

> **实施状态（2026-11-09 核对）：已交付。** 下方复选框是当时的实施过程记录，未勾选不代表功能缺失；真实完成度以 `docs/project-overview.md` 与 `python -m pytest` 为准。

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 给竞品监控 Agent 增加本机 Web 管理台（FastAPI + Jinja2 + ECharts）：看板/产品/告警/通知 4 页，浏览器内完成产品注册/暂停/恢复、手动触发巡检、critical 告警 HITL 确认。

**架构：** `python main.py --serve` 单进程：FastAPI(127.0.0.1:8000) + APScheduler BackgroundScheduler + 线程池 TaskRunner。巡检任务经 TaskRunner 在后台线程运行独立 Agent 实例，critical 中断登记进内存 PendingRegistry，UI 轮询展示，approve/reject 调 `agent.resume()`；超时自动拒绝。

**技术栈：** FastAPI + uvicorn（新增）、Jinja2（已有）、ECharts 5（本地 vendor）、pytest（TestClient，零网络）。

**规格：** `docs/superpowers/specs/2026-08-30-web-console-design.md`

> **执行约定（遵守用户 git 规则）**：计划中每个「Commit」步骤执行时须先向用户展示变更摘要，待确认后才提交；不自动 push。

---

## 文件结构

```
webapp/
├── __init__.py         # 包标记
├── app.py              # create_app(): FastAPI、templates、static、路由注册、lifespan
├── pages.py            # 4 个页面路由（HTML 骨架）
├── api.py              # /api/* JSON 端点（复用 tools/ + storage/）
├── hitl.py             # PendingRegistry + TaskRunner（HITL 桥接核心）
├── scheduler_web.py    # BackgroundScheduler + web 巡检 job（经 TaskRunner 提交）
├── templates/
│   ├── base.html       # 侧边栏布局 + 公共 script
│   ├── dashboard.html  # 概览
│   ├── products.html   # 产品
│   ├── alerts.html     # 告警
│   └── notifications.html  # 通知
└── static/
    ├── app.css
    ├── app.js          # api()/esc()/fmtTime()/pendingHtml()/decideHitl()/pollHitl()
    ├── dashboard.js / products.js / alerts.js / notifications.js
    └── vendor/echarts.min.js   # 本地 vendor（防 CDN 劫持）
```

修改：`config.py`（+3 配置项）、`requirements.txt`（+fastapi/uvicorn）、`storage/database.py`（+2 查询方法）、`scheduler/job.py`（抽出 `build_check_task`）、`main.py`（+`--serve`）、`README.md` / `docs/usage-guide.md` / `CLAUDE.md`（+Web 用法与架构说明）。

**接口偏差说明（相对规格 5 节与 4.4 节，均已在各任务中体现）**：
1. 含 product_id 的端点全部改用 **query 参数**（如 `POST /api/products/check?product_id=github:facebook/react`）而非路径参数——uvicorn 会把 `%2F` 预解码为 `/`，`github:facebook/react` 这类含斜杠的 id 无法可靠走路径参数。接口语义与规格一致。
2. 重复决策返回 **404**（token 已消费，与"未知 token"统一，规格原写 409）。
3. 调度器接入方式微调：web 模式采用 **BackgroundScheduler + 独立 job 经 TaskRunner 提交**（替换规格 4.4 的 `run_daily_check(on_pending)` 回调方案）——所有巡检（手动/调度）统一走 TaskRunner，调度线程不被同步 run 阻塞，CLI `--schedule` 行为零改动（`build_check_task` 抽出后 CLI 路径不变）。

---

## 任务 1：依赖与配置

**文件：**
- 修改：`config.py`（文件末尾追加）
- 修改：`requirements.txt`

- [ ] **步骤 1：config.py 追加 Web 配置**

在 `config.py` 末尾（`SCHEDULE_RUN_ON_START` 之后）追加：

```python
# --- Web console ---
WEB_HOST: str = os.getenv("WEB_HOST", "127.0.0.1")
WEB_PORT: int = int(os.getenv("WEB_PORT", "8000"))
# Critical alerts awaiting human confirmation auto-reject after this many minutes.
HITL_TIMEOUT_MINUTES: int = int(os.getenv("HITL_TIMEOUT_MINUTES", "30"))
```

- [ ] **步骤 2：requirements.txt 追加**

```text
fastapi>=0.110.0
uvicorn>=0.29.0
```

然后运行 `pip install fastapi uvicorn`（或 `pip install -r requirements.txt`）。

- [ ] **步骤 3：回归验证（不新增测试，确认无破坏）**

运行：`python -m pytest -q`

预期：全部通过（66 项，~7s）。config 追加项不影响任何现有测试。

---

## 任务 2：FastAPI 骨架与 4 页面路由

**文件：**
- 创建：`webapp/__init__.py`、`webapp/app.py`、`webapp/pages.py`
- 创建：`webapp/templates/base.html`、`dashboard.html`、`products.html`、`alerts.html`、`notifications.html`（本任务为骨架）
- 创建：`webapp/static/.gitkeep`（占位，保证 mount 成功）
- 测试：`tests/test_webapp.py`（本任务仅页面用例）

- [ ] **步骤 1：编写失败的测试**

创建 `tests/test_webapp.py`：

```python
"""Web 管理台页面与 API 测试（TestClient，零网络）。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from webapp.app import create_app


@pytest.fixture
def client(tmp_db):
    app = create_app(scheduler_enabled=False, timeout_minutes=5)
    with TestClient(app) as c:
        yield c


def test_pages_render(client):
    for path in ["/", "/products", "/alerts", "/notifications"]:
        r = client.get(path)
        assert r.status_code == 200
        assert "竞品监控" in r.text
```

（`tmp_db` 来自 `tests/conftest.py`。本任务里 `create_app(scheduler_enabled=False)` 关闭调度器，避免依赖尚不存在的 `scheduler_web`。）

- [ ] **步骤 2：运行测试验证失败**

运行：`python -m pytest tests/test_webapp.py -v`
预期：FAIL，`ModuleNotFoundError: No module named 'webapp'`

- [ ] **步骤 3：创建包与模板**

`webapp/__init__.py`：

```python
"""Web 管理台：FastAPI + Jinja2 + ECharts（本机 127.0.0.1）。"""
```

`webapp/templates/base.html`：

```html
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>竞品监控管理台</title>
<link rel="stylesheet" href="/static/app.css">
</head>
<body>
<div class="layout">
  <aside class="sidebar">
    <div class="brand">📡 竞品监控</div>
    <nav>
      <a href="/" class="{{ 'active' if active == 'dashboard' else '' }}">📊 概览</a>
      <a href="/products" class="{{ 'active' if active == 'products' else '' }}">📦 产品</a>
      <a href="/alerts" class="{{ 'active' if active == 'alerts' else '' }}">🔔 告警</a>
      <a href="/notifications" class="{{ 'active' if active == 'notifications' else '' }}">📮 通知</a>
    </nav>
    <div id="hitl-badge" class="hitl-badge" hidden></div>
  </aside>
  <main class="content">
    {% block content %}{% endblock %}
  </main>
</div>
<script src="/static/app.js"></script>
{% block scripts %}{% endblock %}
</body>
</html>
```

4 个页面模板（本任务骨架，任务 5 填内容）：

`dashboard.html`：

```html
{% extends "base.html" %}
{% block content %}
<div class="page-head">
  <h1>概览</h1>
  <button class="btn primary" id="btn-check-all">⚡ 立即巡检全部</button>
</div>
<div class="kpi-row">
  <div class="kpi"><span>活跃产品</span><b id="kpi-products">-</b></div>
  <div class="kpi"><span>今日告警</span><b id="kpi-alerts">-</b></div>
  <div class="kpi"><span>待确认</span><b id="kpi-pending">-</b></div>
  <div class="kpi"><span>通知成功率 7d</span><b id="kpi-notify">-</b></div>
</div>
<div id="pending-banner" class="banner" hidden></div>
<div id="chart-overview" class="panel" style="height:320px"></div>
<div class="panel">
  <h2>最近告警</h2>
  <table class="table">
    <thead><tr><th>时间</th><th>产品</th><th>类型</th><th>级别</th><th>详情</th></tr></thead>
    <tbody id="recent-alerts"></tbody>
  </table>
</div>
{% endblock %}
{% block scripts %}
<script src="/static/vendor/echarts.min.js"></script>
<script src="/static/dashboard.js"></script>
{% endblock %}
```

`products.html`：

```html
{% extends "base.html" %}
{% block content %}
<div class="page-head">
  <h1>产品 <span class="muted" id="product-count"></span></h1>
  <button class="btn primary" id="btn-new-product">＋ 注册产品</button>
</div>
<div id="register-form" class="panel" hidden>
  <div class="form-grid">
    <input id="reg-id" type="text" placeholder="product_id（如 github:facebook/react）">
    <select id="reg-source">
      <option value="github">github</option>
      <option value="ecommerce_demo">ecommerce_demo</option>
      <option value="ecommerce_http">ecommerce_http</option>
      <option value="appstore">appstore</option>
    </select>
    <input id="reg-metric" type="text" placeholder="metric（如 latest_version/price/rating）">
    <input id="reg-args" type="text" placeholder="args JSON（可选）">
    <button class="btn primary" id="btn-save-product">保存</button>
  </div>
  <p class="muted" id="reg-error" style="color:#dc2626"></p>
</div>
<div class="panel">
  <table class="table">
    <thead><tr><th>产品</th><th>源</th><th>指标</th><th>状态</th><th>操作</th></tr></thead>
    <tbody id="products-tbody"></tbody>
  </table>
</div>
{% endblock %}
{% block scripts %}
<script src="/static/products.js"></script>
{% endblock %}
```

`alerts.html`：

```html
{% extends "base.html" %}
{% block content %}
<div class="page-head"><h1>告警</h1></div>
<div id="hitl-section" class="banner" hidden></div>
<div class="panel">
  <div class="form-grid">
    <select id="filter-days">
      <option value="1">1 天</option>
      <option value="7" selected>7 天</option>
      <option value="30">30 天</option>
    </select>
    <select id="filter-severity">
      <option value="">全部级别</option>
      <option value="critical">critical</option>
      <option value="warning">warning</option>
      <option value="info">info</option>
    </select>
    <input id="filter-product" type="text" placeholder="产品 ID 筛选">
    <button class="btn" id="btn-refresh-alerts">刷新</button>
  </div>
  <table class="table">
    <thead><tr><th>时间</th><th>产品</th><th>类型</th><th>级别</th><th>详情</th><th>通知</th></tr></thead>
    <tbody id="alerts-tbody"></tbody>
  </table>
</div>
{% endblock %}
{% block scripts %}
<script src="/static/alerts.js"></script>
{% endblock %}
```

`notifications.html`：

```html
{% extends "base.html" %}
{% block content %}
<div class="page-head"><h1>通知</h1></div>
<div class="kpi-row">
  <div class="kpi"><span>成功率 7d</span><b id="notify-rate">-</b></div>
  <div class="kpi"><span>发送 / 失败</span><b id="notify-count">-</b></div>
  <div class="kpi"><span>按通道</span><b id="notify-channels">-</b></div>
</div>
<div class="panel">
  <table class="table">
    <thead><tr><th>时间</th><th>产品</th><th>通道</th><th>结果</th><th>消息</th></tr></thead>
    <tbody id="notifications-tbody"></tbody>
  </table>
</div>
{% endblock %}
{% block scripts %}
<script src="/static/notifications.js"></script>
{% endblock %}
```

创建 `webapp/static/.gitkeep`（空文件即可）。

- [ ] **步骤 4：编写 app.py 与 pages.py**

`webapp/app.py`：

```python
"""FastAPI 应用工厂：Web 管理台（页面 + JSON API + HITL 队列 + 调度器）。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from webapp import api, pages
from webapp.hitl import PendingRegistry, TaskRunner

BASE_DIR = Path(__file__).parent


def create_app(scheduler_enabled: bool = True, timeout_minutes: int | None = None) -> FastAPI:
    registry = PendingRegistry(timeout_minutes=timeout_minutes)
    runner = TaskRunner(registry)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        registry.start_timeout_loop()
        scheduler = None
        if scheduler_enabled:
            from webapp.scheduler_web import start_scheduler

            scheduler = start_scheduler(app.state.runner)
        yield
        if scheduler is not None:
            scheduler.shutdown(wait=False)
        registry.stop_timeout_loop()

    app = FastAPI(title="competitor-monitor web console", lifespan=lifespan)
    app.state.registry = registry
    app.state.runner = runner
    app.state.templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
    app.include_router(pages.router)
    app.include_router(api.router)
    return app
```

`webapp/pages.py`：

```python
"""页面路由：Jinja2 渲染 HTML 骨架，数据由前端 fetch /api/* 填充。"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

router = APIRouter()


def _render(request: Request, name: str, active: str) -> HTMLResponse:
    templates = request.app.state.templates
    return templates.TemplateResponse(name, {"request": request, "active": active})


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    return _render(request, "dashboard.html", "dashboard")


@router.get("/products", response_class=HTMLResponse)
def products(request: Request):
    return _render(request, "products.html", "products")


@router.get("/alerts", response_class=HTMLResponse)
def alerts(request: Request):
    return _render(request, "alerts.html", "alerts")


@router.get("/notifications", response_class=HTMLResponse)
def notifications(request: Request):
    return _render(request, "notifications.html", "notifications")
```

注意：`webapp/api.py` 与 `webapp/hitl.py` 在本任务尚不存在——`create_app` 内 `from webapp import api, pages` 会失败。**本任务先创建占位 `webapp/hitl.py`（仅 `PendingRegistry`/`TaskRunner` 两个类名占位，见步骤 5）与 `webapp/api.py`（仅空 router，见步骤 5）**，任务 3/4 再充实。

- [ ] **步骤 5：创建占位 hitl.py 与 api.py**

`webapp/hitl.py`（占位，任务 3 全文替换）：

```python
"""HITL 桥接占位——任务 3 全文替换。"""

from typing import Any  # noqa: F401  (placeholder)


class PendingRegistry:  # noqa: D401 (placeholder)
    pass


class TaskRunner:  # noqa: D401 (placeholder)
    pass
```

`webapp/api.py`（占位，任务 4 全文替换）：

```python
"""API 占位——任务 4 全文替换。"""

from fastapi import APIRouter

router = APIRouter(prefix="/api")
```

- [ ] **步骤 6：运行测试验证通过**

运行：`python -m pytest tests/test_webapp.py -v`
预期：PASS（4 个页面全 200）。

- [ ] **步骤 7：Commit**

```bash
git add config.py requirements.txt webapp/ tests/test_webapp.py
git commit -m "feat(web): FastAPI skeleton with 4 page routes"
```

（执行时先向用户展示摘要再提交，下同。）

---

## 任务 3：HITL 桥接核心（PendingRegistry + TaskRunner）

**文件：**
- 修改：`webapp/hitl.py`（全文替换占位）
- 测试：`tests/test_hitl.py`

- [ ] **步骤 1：编写失败的测试**

创建 `tests/test_hitl.py`：

```python
"""PendingRegistry / TaskRunner 单元测试（无 LLM、无网络）。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from webapp.hitl import PendingRegistry, TaskRunner


class FakeAgent:
    """记录 resume 决策的假 agent。"""

    def __init__(self, pending=None):
        self._pending = pending or []
        self.decisions: list[bool] = []

    def run(self, task: str):
        return "【检查报告】完成", self._pending

    def resume(self, decision: bool) -> str:
        self.decisions.append(decision)
        return "完成"


def test_registry_add_list_pop():
    reg = PendingRegistry(timeout_minutes=5)
    run = reg.add(FakeAgent(), "task", [{"severity": "critical"}])
    assert len(reg.list_pending()) == 1
    assert reg.list_pending()[0].token == run.token
    assert reg.pop(run.token) is not None
    assert reg.pop(run.token) is None  # 第二次 pop 幂等


def test_registry_expire_overdue_rejects():
    reg = PendingRegistry(timeout_minutes=5)
    agent = FakeAgent()
    reg.add(agent, "task", [])
    past = datetime.now() + timedelta(minutes=10)
    expired = reg.expire_overdue(now=past)
    assert len(expired) == 1
    assert agent.decisions == [False]  # 自动拒绝
    assert reg.list_pending() == []


def test_registry_not_expired_kept():
    reg = PendingRegistry(timeout_minutes=30)
    reg.add(FakeAgent(), "task", [])
    reg.expire_overdue()  # now < deadline
    assert len(reg.list_pending()) == 1


def test_task_runner_registers_pending():
    def factory():
        return FakeAgent(pending=[{"severity": "critical", "detail": "d"}])

    reg = PendingRegistry(timeout_minutes=5)
    runner = TaskRunner(reg, agent_factory=factory)
    fut = runner.submit_check("检查 H1")
    pending = fut.result(timeout=5)
    assert len(pending) == 1
    assert len(reg.list_pending()) == 1
    assert runner.running == 0


def test_task_runner_error_keeps_count_sane():
    from agent.core import AgentError

    def factory():
        raise AgentError("no api key")

    reg = PendingRegistry(timeout_minutes=5)
    runner = TaskRunner(reg, agent_factory=factory)
    fut = runner.submit_check("x")
    with pytest.raises(AgentError):
        fut.result(timeout=5)
    assert runner.running == 0
```

- [ ] **步骤 2：运行测试验证失败**

运行：`python -m pytest tests/test_hitl.py -v`
预期：FAIL（占位类无 `add`/`expire_overdue` 等属性）。

- [ ] **步骤 3：实现 hitl.py**

全文替换 `webapp/hitl.py`：

```python
"""HITL 桥接：线程池执行巡检任务，critical 中断登记到 PendingRegistry 供 Web 确认。

- 每次巡检新建独立 Agent 实例：Agent.resume() 绑定实例的 _last_message，
  多个 run 共享同一实例会互相覆盖 thread_id。
- 进程重启后 registry 丢失：重启前的 pending 无法续批（等效拒绝），
  agent 侧的 eval_runs 已完成记录。
"""

from __future__ import annotations

import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

import config

logger = logging.getLogger(__name__)


@dataclass
class PendingRun:
    """一次中断在 HITL 门的巡检运行。"""

    token: str
    agent: Any            # Agent 实例（已 run() 暂停在 confirm 节点）
    task: str             # 任务消息（thread_id 由其哈希决定）
    alerts: list[dict[str, Any]]
    created_at: datetime
    deadline: datetime


class PendingRegistry:
    """线程安全的待确认 HITL 集合（内存态）。"""

    def __init__(self, timeout_minutes: int | None = None) -> None:
        self._timeout = timedelta(minutes=timeout_minutes or config.HITL_TIMEOUT_MINUTES)
        self._pending: dict[str, PendingRun] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def add(self, agent: Any, task: str, alerts: list[dict[str, Any]]) -> PendingRun:
        now = datetime.now()
        run = PendingRun(
            token=uuid.uuid4().hex,
            agent=agent,
            task=task,
            alerts=alerts,
            created_at=now,
            deadline=now + self._timeout,
        )
        with self._lock:
            self._pending[run.token] = run
        return run

    def pop(self, token: str) -> PendingRun | None:
        with self._lock:
            return self._pending.pop(token, None)

    def list_pending(self) -> list[PendingRun]:
        with self._lock:
            return sorted(self._pending.values(), key=lambda r: r.created_at)

    def expire_overdue(self, now: datetime | None = None) -> list[PendingRun]:
        """对超时 pending 自动拒绝（resume(False)）并移除，返回被处理列表。"""
        now = now or datetime.now()
        with self._lock:
            expired = [r for r in self._pending.values() if r.deadline < now]
            for r in expired:
                del self._pending[r.token]
        for r in expired:
            logger.info("HITL timeout: rejecting %s (%s)", r.token, r.task[:60])
            try:
                r.agent.resume(False)
            except Exception as e:  # noqa: BLE001 — 记录并保持循环存活
                logger.error("HITL timeout resume failed for %s: %s", r.token, e)
        return expired

    def start_timeout_loop(self, interval_seconds: float = 30.0) -> None:
        """启动 daemon 轮询线程，定期拒绝过期 pending。"""

        def _loop() -> None:
            while not self._stop.is_set():
                self._stop.wait(interval_seconds)
                self.expire_overdue()

        t = threading.Thread(target=_loop, name="hitl-timeout", daemon=True)
        t.start()

    def stop_timeout_loop(self) -> None:
        self._stop.set()


class TaskRunner:
    """巡检执行器：任务提交到线程池，critical 中断登记 registry。"""

    def __init__(
        self,
        registry: PendingRegistry,
        agent_factory: Callable[[], Any] | None = None,
        max_workers: int = 4,
    ) -> None:
        from agent.core import Agent

        self.registry = registry
        self._agent_factory = agent_factory or Agent
        self._executor = ThreadPoolExecutor(max_workers=max_workers)
        self._running = 0
        self._lock = threading.Lock()

    @property
    def running(self) -> int:
        """已提交未完成的巡检数。"""
        with self._lock:
            return self._running

    def submit_check(self, task: str):
        """异步提交一次巡检任务，返回 concurrent.futures.Future。"""
        with self._lock:
            self._running += 1
        future = self._executor.submit(self._run_once, task)
        future.add_done_callback(lambda f: self._finish(future))
        return future

    def _finish(self, future: Any) -> None:
        with self._lock:
            self._running -= 1
        try:
            future.result()
        except Exception as e:  # noqa: BLE001
            logger.error("Check task failed: %s", e)

    def _run_once(self, task: str) -> list[dict[str, Any]]:
        agent = self._agent_factory()
        _answer, pending = agent.run(task)
        if pending:
            self.registry.add(agent, task, pending)
        return pending
```

- [ ] **步骤 4：运行测试验证通过**

运行：`python -m pytest tests/test_hitl.py tests/test_webapp.py -v`
预期：全部 PASS（hitl 5 项 + webapp 1 项；webapp 占位 api/hitl 仍可用）。

- [ ] **步骤 5：Commit**

```bash
git add webapp/hitl.py tests/test_hitl.py
git commit -m "feat(web): PendingRegistry + TaskRunner HITL bridge"
```

---

## 任务 4：数据查询方法与全部 API 端点

**文件：**
- 修改：`storage/database.py`（新增 `query_alerts`/`query_notifications`/`query_notifications_for_alert`）
- 修改：`scheduler/job.py`（抽出 `build_check_task`）
- 修改：`webapp/api.py`（全文替换占位）
- 测试：`tests/test_database.py`（+3 用例）、`tests/test_webapp.py`（+API 用例）

- [ ] **步骤 1：编写失败的 storage 测试**

在 `tests/test_database.py` 末尾追加：

```python
def test_query_alerts_filters(tmp_db):
    tmp_db.insert_alert("ecommerce:P1", "price_drop", "critical", "跌 38%")
    tmp_db.insert_alert("ecommerce:P1", "price_drop", "info", "小跌")
    tmp_db.insert_alert("github:react", "version_upgrade", "info", "v20")
    all_rows = tmp_db.query_alerts(days=7)
    assert len(all_rows) == 3
    crit = tmp_db.query_alerts(days=7, severity="critical")
    assert len(crit) == 1 and crit[0]["severity"] == "critical"
    pid = tmp_db.query_alerts(days=7, product_id="github:react")
    assert len(pid) == 1 and pid[0]["product_id"] == "github:react"


def test_query_notifications_and_for_alert(tmp_db):
    alert_id = tmp_db.insert_alert("ecommerce:P1", "price_drop", "critical", "d")
    tmp_db.insert_notification_log(alert_id, "ecommerce:P1", "feishu", True, message="m1")
    rows = tmp_db.query_notifications(days=7)
    assert len(rows) == 1 and rows[0]["channel"] == "feishu"
    for_alert = tmp_db.query_notifications_for_alert(alert_id)
    assert len(for_alert) == 1 and for_alert[0]["success"] == 1


def test_query_alerts_attaches_notifications(tmp_db):
    alert_id = tmp_db.insert_alert("ecommerce:P1", "price_drop", "critical", "d")
    tmp_db.insert_notification_log(alert_id, "ecommerce:P1", "console", True, message="m")
    rows = tmp_db.query_alerts(days=7)
    assert "notifications" in rows[0]
    assert rows[0]["notifications"][0]["channel"] == "console"
```

- [ ] **步骤 2：运行测试验证失败**

运行：`python -m pytest tests/test_database.py -v`
预期：FAIL，`AttributeError`（方法不存在）。

- [ ] **步骤 3：实现 storage 查询方法**

在 `storage/database.py` 的 `find_recent_alert` 之后插入：

```python
    def query_alerts(
        self,
        days: int = 7,
        severity: str | None = None,
        product_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Alerts within the window (optional filters), newest first.

        Each row carries "notifications": list of {channel, success, error,
        sent_at} for that alert (may be empty).
        """
        sql = "SELECT * FROM alerts WHERE created_at >= ?"
        params: list[Any] = [_iso_days_ago(days)]
        if severity:
            sql += " AND severity = ?"
            params.append(severity)
        if product_id:
            sql += " AND product_id = ?"
            params.append(product_id)
        sql += " ORDER BY created_at DESC LIMIT 200"
        rows = self.execute(sql, tuple(params))
        for r in rows:
            r["notifications"] = self.query_notifications_for_alert(r["id"])
        return rows

    def query_notifications(self, days: int = 7, limit: int = 200) -> list[dict[str, Any]]:
        """Notification log rows within the window, newest first."""
        return self.execute(
            "SELECT * FROM notification_logs WHERE sent_at >= ? "
            "ORDER BY sent_at DESC LIMIT ?",
            (_iso_days_ago(days), limit),
        )

    def query_notifications_for_alert(self, alert_id: int) -> list[dict[str, Any]]:
        """Notification attempts for one alert, newest first."""
        return self.execute(
            "SELECT channel, success, error, sent_at FROM notification_logs "
            "WHERE alert_id = ? ORDER BY sent_at DESC",
            (alert_id,),
        )
```

- [ ] **步骤 4：运行 storage 测试验证通过**

运行：`python -m pytest tests/test_database.py -v`
预期：PASS（含新增 3 项）。

- [ ] **步骤 5：抽出 build_check_task（scheduler/job.py）**

修改 `scheduler/job.py`：在 `run_daily_check` 前新增：

```python
def build_check_task(product: dict) -> str:
    """从注册表行构造巡检任务消息（CLI 与 Web 共用）。"""
    pid = product["product_id"]
    return (
        f"对注册产品 {pid} 执行例行巡检：用 {product['source']} 源采集 "
        f"{product['metric']} 指标，与 30 天基线对比，异常则告警。"
        f"采集参数: {product.get('args') or {}}"
    )
```

并将 `run_daily_check` 体内的 task 构造（5 行 f-string，`pid = product["product_id"]` 起）替换为：

```python
    task = build_check_task(product)
```

（`run_daily_check` 其余行为不变。）

- [ ] **步骤 6：编写失败的 API 测试**

在 `tests/test_webapp.py` 追加（注意：本任务测试暂不含触发巡检类端点，任务 7 覆盖）：

```python
def test_overview_shape(client, tmp_db):
    tmp_db.insert_alert("ecommerce:P1", "price_drop", "critical", "跌 38%")
    d = client.get("/api/overview").json()
    assert d["active_products"] == 0
    assert d["today_alerts"] == 1
    assert d["pending_count"] == 0
    assert d["running"] == 0
    assert set(d["notification_7d"]) == {"success_rate", "total", "sent"}
    assert len(d["recent_alerts"]) == 1


def test_products_crud(client, tmp_db):
    r = client.post("/api/products", json={
        "product_id": "ecommerce:P1", "source": "ecommerce_demo", "metric": "price",
    })
    assert r.status_code == 200
    body = r.json()
    assert body["registered"] is True

    d = client.get("/api/products").json()
    assert d["count"] == 1
    assert d["products"][0]["active"] == 1

    r = client.post("/api/products/pause", params={"product_id": "ecommerce:P1"})
    assert r.json()["deactivated"] is True

    r = client.post("/api/products/resume", params={"product_id": "ecommerce:P1"})
    assert r.json()["active"] is True
    d = client.get("/api/products").json()
    assert d["products"][0]["active"] == 1


def test_register_invalid_source_400(client):
    r = client.post("/api/products", json={
        "product_id": "x:1", "source": "nope", "metric": "m",
    })
    assert r.status_code == 400


def test_pause_unknown_product_404(client):
    r = client.post("/api/products/pause", params={"product_id": "nope:1"})
    assert r.status_code == 404


def test_series_unknown_product_404(client):
    r = client.get("/api/products/series", params={"product_id": "nope:1"})
    assert r.status_code == 404


def test_series_returns_points_and_baseline(client, tmp_db):
    client.post("/api/products", json={
        "product_id": "ecommerce:P1", "source": "ecommerce_demo", "metric": "price",
    })
    from tools.helpers import get_db
    get_db().insert_raw("ecommerce:P1", "price", 50.0, "2026-08-29T09:00:00")
    get_db().insert_raw("ecommerce:P1", "price", 55.0, "2026-08-30T09:00:00")
    d = client.get("/api/products/series", params={
        "product_id": "ecommerce:P1", "days": 30,
    }).json()
    assert d["metric"] == "price"
    assert len(d["points"]) == 2
    assert d["points"][0]["value"] == 50.0


def test_alerts_api_filters(client, tmp_db):
    from tools.helpers import get_db
    get_db().insert_alert("ecommerce:P1", "price_drop", "critical", "d1")
    get_db().insert_alert("github:react", "version_upgrade", "info", "d2")
    d = client.get("/api/alerts", params={"days": 7, "severity": "critical"}).json()
    assert len(d["alerts"]) == 1
    assert d["alerts"][0]["notifications"] == []
    d = client.get("/api/alerts", params={"days": 7}).json()
    assert len(d["alerts"]) == 2


def test_notifications_api(client, tmp_db):
    from tools.helpers import get_db
    get_db().insert_alert("ecommerce:P1", "price_drop", "critical", "d")
    alert_id = get_db().execute("SELECT id FROM alerts")[0]["id"]
    get_db().insert_notification_log(alert_id, "ecommerce:P1", "console", True, message="m")
    d = client.get("/api/notifications", params={"days": 7}).json()
    assert d["summary"]["total_attempts"] == 1
    assert len(d["logs"]) == 1


def test_hitl_decision_unknown_404(client):
    r = client.post("/api/hitl/deadbeef/decision", json={"decision": "approve"})
    assert r.status_code == 404


def test_hitl_decision_invalid_422(client):
    from webapp.hitl import PendingRegistry
    reg = PendingRegistry(timeout_minutes=5)
    run = reg.add(object(), "task", [])
    from webapp.hitl import TaskRunner
    client.app.state.registry, client.app.state.runner = reg, None
    r = client.post(f"/api/hitl/{run.token}/decision", json={"decision": "maybe"})
    assert r.status_code == 422  # pydantic pattern 校验拒绝
```

（`test_hitl_decision_invalid_422` 中替换 app.state 仅为让路由可用；实际错误在 pydantic 层返回 422，断言按实际行为写 422。）

- [ ] **步骤 7：运行测试验证失败**

运行：`python -m pytest tests/test_webapp.py -v`
预期：FAIL（`/api/products` 等 404，api.py 还是占位空 router）。

- [ ] **步骤 8：实现 webapp/api.py**

全文替换 `webapp/api.py`：

```python
"""JSON API：全部数据操作复用 tools/ 与 storage/ 的确定性函数。

注意：含 product_id 的端点使用 query 参数而非路径参数——
uvicorn 会把 %2F 预解码为 /，github:facebook/react 这类含斜杠的 id
无法可靠走路径参数。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from scheduler.job import build_check_task
from tools import registry as registry_tools
from tools.helpers import get_db

router = APIRouter(prefix="/api")


def _registry(request: Request):
    return request.app.state.registry


def _runner(request: Request):
    return request.app.state.runner


def _find_product(db, product_id: str) -> dict | None:
    for r in db.list_products(active_only=False):
        if r["product_id"] == product_id:
            return r
    return None


# --- overview ---

@router.get("/overview")
def overview(request: Request):
    db = get_db()
    today = datetime.now().date().isoformat() + "T00:00:00"
    n_today = db.execute(
        "SELECT COUNT(*) AS n FROM alerts WHERE created_at >= ?", (today,)
    )[0]["n"]
    pending = _registry(request).list_pending()
    notif = db.notification_summary(7)
    recent = db.query_alerts(days=7)[:10]
    return {
        "active_products": len(db.list_products(active_only=True)),
        "today_alerts": n_today,
        "pending_count": len(pending),
        "pending": [{"token": r.token, "alerts": r.alerts} for r in pending],
        "notification_7d": {
            "success_rate": notif.get("success_rate"),
            "total": notif.get("total_attempts"),
            "sent": notif.get("successful"),
        },
        "recent_alerts": recent,
        "running": _runner(request).running,
    }


# --- products ---

class ProductCreate(BaseModel):
    product_id: str = Field(min_length=1)
    source: str = Field(min_length=1)
    metric: str = Field(min_length=1)
    args: dict[str, Any] | None = None


@router.get("/products")
def list_products_api(active_only: bool = False):
    return registry_tools.list_products(active_only=active_only)


@router.post("/products")
def create_product(body: ProductCreate):
    if ":" not in body.product_id:
        raise HTTPException(
            400, "product_id 应形如 source:xxx（如 github:facebook/react）"
        )
    try:
        return registry_tools.register_product(
            body.product_id, body.source, body.metric, body.args
        )
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/products/pause")
def pause_product(product_id: str):
    if not _find_product(get_db(), product_id):
        raise HTTPException(404, f"产品不存在: {product_id}")
    return registry_tools.unregister_product(product_id)


@router.post("/products/resume")
def resume_product(product_id: str):
    db = get_db()
    row = _find_product(db, product_id)
    if not row:
        raise HTTPException(404, f"产品不存在: {product_id}")
    db.upsert_product(product_id, row["source"], row["args"], row["metric"])
    return {"active": True, "product_id": product_id}


@router.post("/products/check")
def check_product(product_id: str, request: Request):
    db = get_db()
    row = _find_product(db, product_id)
    if not row:
        raise HTTPException(404, f"产品不存在: {product_id}")
    _runner(request).submit_check(build_check_task(row))
    return {"submitted": True, "product_id": product_id}


@router.post("/check-all")
def check_all(request: Request):
    products = get_db().list_products(active_only=True)
    for p in products:
        _runner(request).submit_check(build_check_task(p))
    return {"submitted": len(products)}


@router.get("/products/series")
def series_api(request: Request, product_id: str, days: int = 30):
    db = get_db()
    row = _find_product(db, product_id)
    if not row:
        raise HTTPException(404, f"产品不存在: {product_id}")
    metric = row["metric"]
    points = db.query_raw(product_id, metric, days)
    baseline = db.get_baseline(product_id, metric, days)
    return {
        "product_id": product_id,
        "metric": metric,
        "points": [
            {"collected_at": p["collected_at"], "value": p["value"]}
            for p in points
        ],
        "baseline": baseline["value"] if baseline else None,
    }


# --- HITL ---

class DecisionIn(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")


@router.get("/hitl/pending")
def hitl_pending(request: Request):
    runs = _registry(request).list_pending()
    return {
        "pending": [
            {
                "token": r.token,
                "alerts": r.alerts,
                "created_at": r.created_at.isoformat(),
                "deadline": r.deadline.isoformat(),
            }
            for r in runs
        ]
    }


@router.post("/hitl/{token}/decision")
def hitl_decision(token: str, body: DecisionIn, request: Request):
    run = _registry(request).pop(token)
    if run is None:
        raise HTTPException(404, "待确认告警不存在或已处理")
    try:
        final_answer = run.agent.resume(body.decision == "approve")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"恢复巡检失败: {e}")
    return {"decision": body.decision, "final_answer": final_answer}


# --- alerts / notifications ---

@router.get("/alerts")
def alerts_api(days: int = 7, severity: str | None = None, product_id: str | None = None):
    return {"alerts": get_db().query_alerts(days, severity, product_id)}


@router.get("/notifications")
def notifications_api(days: int = 7):
    db = get_db()
    return {"summary": db.notification_summary(days), "logs": db.query_notifications(days)}
```

- [ ] **步骤 9：运行测试验证通过**

运行：`python -m pytest tests/test_webapp.py tests/test_database.py -v`
预期：全部 PASS。

- [ ] **步骤 10：Commit**

```bash
git add storage/database.py scheduler/job.py webapp/api.py tests/test_database.py tests/test_webapp.py
git commit -m "feat(web): API endpoints over existing tools/storage"
```

---

## 任务 5：前端页面与静态资源

**文件：**
- 创建：`webapp/static/app.css`、`app.js`、`dashboard.js`、`products.js`、`alerts.js`、`notifications.js`
- 下载：`webapp/static/vendor/echarts.min.js`
- 修改：`tests/test_webapp.py`（渲染断言加强）

- [ ] **步骤 1：下载 ECharts 5 到 vendor**

```bash
mkdir -p webapp/static/vendor && python -c "import urllib.request; urllib.request.urlretrieve('https://cdn.jsdelivr.net/npm/echarts@5.5.1/dist/echarts.min.js', 'webapp/static/vendor/echarts.min.js')"
```

验证：`ls -la webapp/static/vendor/echarts.min.js`，文件大小应 >500KB（约 1MB）。
若下载失败（网络受限），停下并告知用户手动放置该文件，不要伪造。

- [ ] **步骤 2：编写失败的渲染断言**

在 `tests/test_webapp.py` 追加：

```python
def test_pages_include_key_elements(client):
    assert "btn-check-all" in client.get("/").text
    assert "products-tbody" in client.get("/products").text
    assert "alerts-tbody" in client.get("/alerts").text
    assert "notifications-tbody" in client.get("/notifications").text
    assert "echarts.min.js" in client.get("/").text
```

- [ ] **步骤 3：运行测试验证当前失败**

运行：`python -m pytest tests/test_webapp.py::test_pages_include_key_elements -v`
预期：FAIL（`echarts.min.js` 缺失；部分 id 已在任务 2 模板里，JS 引用缺失）。

- [ ] **步骤 4：编写 app.css**

创建 `webapp/static/app.css`：

```css
:root {
  --bg: #f1f5f9; --panel: #fff; --sidebar: #1e293b; --text: #0f172a;
  --muted: #64748b; --accent: #2563eb; --danger: #dc2626; --warn: #f59e0b; --ok: #16a34a;
}
* { box-sizing: border-box; }
body { margin: 0; font-family: system-ui, "Segoe UI", "Microsoft YaHei", sans-serif; background: var(--bg); color: var(--text); }
.layout { display: flex; min-height: 100vh; }
.sidebar { width: 200px; background: var(--sidebar); color: #cbd5e1; padding: 16px 12px; flex-shrink: 0; }
.brand { font-weight: 700; color: #fff; font-size: 15px; margin-bottom: 18px; }
.sidebar a { display: block; padding: 8px 10px; border-radius: 6px; color: #cbd5e1; text-decoration: none; margin-bottom: 2px; }
.sidebar a:hover { background: #334155; }
.sidebar a.active { background: var(--accent); color: #fff; }
.hitl-badge { margin-top: 16px; background: #b45309; color: #fff; border-radius: 6px; padding: 6px 10px; font-size: 12px; }
.content { flex: 1; padding: 20px 24px; min-width: 0; }
.page-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; }
h1 { font-size: 20px; margin: 0; }
.btn { border: 1px solid #cbd5e1; background: #fff; border-radius: 6px; padding: 6px 12px; cursor: pointer; font-size: 13px; }
.btn.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
.btn.danger { background: var(--danger); border-color: var(--danger); color: #fff; }
.btn.ok { background: var(--ok); border-color: var(--ok); color: #fff; }
.btn:disabled { opacity: .5; cursor: not-allowed; }
.kpi-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin-bottom: 16px; }
.kpi { background: var(--panel); border-radius: 8px; padding: 12px 16px; }
.kpi span { color: var(--muted); font-size: 12px; }
.kpi b { display: block; font-size: 22px; margin-top: 4px; }
.banner { background: #fef3c7; border: 1px solid var(--warn); border-radius: 8px; padding: 10px 14px; margin-bottom: 16px; font-size: 13px; color: #78350f; }
.banner .pending-item { margin: 4px 0; }
.panel { background: var(--panel); border-radius: 8px; padding: 14px 16px; margin-bottom: 16px; }
.panel h2 { font-size: 14px; margin: 0 0 10px; }
.table { width: 100%; border-collapse: collapse; font-size: 13px; }
.table th, .table td { text-align: left; padding: 8px 10px; border-bottom: 1px solid #e2e8f0; }
.table th { color: var(--muted); font-weight: 600; font-size: 12px; }
.badge { padding: 2px 8px; border-radius: 10px; font-size: 12px; }
.badge.critical { background: #fee2e2; color: var(--danger); }
.badge.warning { background: #fef3c7; color: #b45309; }
.badge.info { background: #e0f2fe; color: #0369a1; }
.badge.ok { background: #dcfce7; color: var(--ok); }
.badge.err { background: #fecaca; color: var(--danger); }
.form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)) auto; gap: 8px; align-items: end; margin-bottom: 8px; }
input[type=text], select { padding: 6px 8px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 13px; width: 100%; }
.muted { color: var(--muted); font-size: 12px; }
.detail-row td { background: #f8fafc; }
.pending-item button { margin-left: 6px; }
```

- [ ] **步骤 5：编写 app.js**

创建 `webapp/static/app.js`：

```javascript
// 公共：API 封装 / 工具函数 / HITL 轮询
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || res.status + " " + res.statusText);
  return data;
}
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function fmtTime(iso) { return (iso || "").replace("T", " ").slice(0, 16); }
function sevBadge(s) {
  const m = { critical: "critical", warning: "warning", info: "info" };
  return '<span class="badge ' + (m[s] || "info") + '">' + esc(s) + "</span>";
}
function pendingHtml(pendings) {
  return (pendings || []).map(p =>
    p.alerts.map(a =>
      '<div class="pending-item">⚠️ <b>' + esc(a.product_id) + "</b> " + sevBadge(a.severity) +
      " " + esc(a.detail) +
      ' <button class="btn ok" onclick="decideHitl(\'' + p.token + "','approve')\">approve</button>" +
      ' <button class="btn danger" onclick="decideHitl(\'' + p.token + "','reject')\">reject</button></div>"
    ).join("")
  ).join("");
}
async function decideHitl(token, decision) {
  try {
    await api("/api/hitl/" + encodeURIComponent(token) + "/decision", {
      method: "POST",
      body: JSON.stringify({ decision: decision }),
    });
    location.reload();
  } catch (e) { alert("操作失败: " + e.message); }
}
async function pollHitl() {
  try {
    const d = await api("/api/hitl/pending");
    const badge = document.getElementById("hitl-badge");
    if (badge) {
      badge.hidden = d.pending.length === 0;
      badge.textContent = "⚠️ " + d.pending.length + " 条待确认";
    }
  } catch (e) { /* 服务未就绪时静默 */ }
}
document.addEventListener("DOMContentLoaded", () => { pollHitl(); setInterval(pollHitl, 10000); });
```

- [ ] **步骤 6：编写各页 JS**

`webapp/static/dashboard.js`：

```javascript
// 概览页
let overviewChart = null;

async function loadOverview() {
  const d = await api("/api/overview");
  document.getElementById("kpi-products").textContent = d.active_products;
  document.getElementById("kpi-alerts").textContent = d.today_alerts;
  document.getElementById("kpi-pending").textContent = d.pending_count;
  const n = d.notification_7d;
  document.getElementById("kpi-notify").textContent =
    n.success_rate == null ? "暂无" : (n.success_rate * 100).toFixed(1) + "%";
  const banner = document.getElementById("pending-banner");
  banner.hidden = d.pending_count === 0;
  banner.innerHTML = pendingHtml(d.pending);
  document.getElementById("recent-alerts").innerHTML = (d.recent_alerts || []).map(a =>
    "<tr><td>" + fmtTime(a.created_at) + "</td><td>" + esc(a.product_id) + "</td><td>" +
    esc(a.alert_type) + "</td><td>" + sevBadge(a.severity) + "</td><td>" + esc(a.detail) + "</td></tr>"
  ).join("");
}

async function loadChart() {
  overviewChart = echarts.init(document.getElementById("chart-overview"));
  const { products } = await api("/api/products?active_only=false");
  const series = [];
  for (const p of products) {
    try {
      const s = await api("/api/products/series?product_id=" + encodeURIComponent(p.product_id) + "&days=7");
      const pts = (s.points || []).filter(pt => typeof pt.value === "number");
      if (pts.length < 2) continue;
      series.push({ name: p.product_id, type: "line", data: pts.map(pt => [pt.collected_at.slice(0, 16), pt.value]) });
    } catch (e) { /* 单个产品失败不影响整体 */ }
  }
  overviewChart.setOption({
    title: { text: "指标总览（近 7 天）", textStyle: { fontSize: 14 } },
    tooltip: { trigger: "axis" },
    legend: { top: 0, type: "scroll" },
    grid: { left: 50, right: 20, top: 36, bottom: 24 },
    xAxis: { type: "category" },
    yAxis: { type: "value" },
    series: series,
  }, true);
}

document.addEventListener("DOMContentLoaded", () => {
  loadOverview().catch(e => console.error(e));
  loadChart().catch(e => console.error(e));
  document.getElementById("btn-check-all").addEventListener("click", async () => {
    const btn = document.getElementById("btn-check-all");
    btn.disabled = true;
    try {
      const r = await api("/api/check-all", { method: "POST" });
      btn.textContent = "已提交 " + r.submitted + " 个巡检";
    } catch (e) { alert("触发失败: " + e.message); }
    setTimeout(() => { btn.disabled = false; btn.textContent = "⚡ 立即巡检全部"; }, 3000);
  });
  window.addEventListener("resize", () => overviewChart && overviewChart.resize());
});
```

`webapp/static/products.js`：

```javascript
// 产品页
async function loadProducts() {
  const { products } = await api("/api/products?active_only=false");
  document.getElementById("product-count").textContent = "（" + products.length + "）";
  document.getElementById("products-tbody").innerHTML = products.map(p => {
    const pid = esc(p.product_id);
    return (
      '<tr>' +
      "<td>" + pid + "</td><td>" + esc(p.source) + "</td><td>" + esc(p.metric) + "</td>" +
      "<td>" + (p.active ? '<span class="badge ok">active</span>' : '<span class="badge info">paused</span>') + "</td>" +
      "<td>" +
      '<button class="btn" onclick="runCheck(\'' + pid + "', this)\">⚡ 巡检</button> " +
      (p.active
        ? '<button class="btn" onclick="pauseProduct(\'' + pid + "')\">暂停</button> "
        : '<button class="btn ok" onclick="resumeProduct(\'' + pid + "')\">恢复</button> ") +
      '<button class="btn" onclick="toggleDetail(\'' + pid + "')\">详情</button>" +
      "</td></tr>" +
      '<tr id="detail-' + pid + '" class="detail-row" hidden><td colspan="5">加载中…</td></tr>'
    );
  }).join("");
}

async function runCheck(pid, btn) {
  btn.disabled = true;
  try {
    await api("/api/products/check?product_id=" + encodeURIComponent(pid), { method: "POST" });
    btn.textContent = "已提交";
  } catch (e) { alert("触发失败: " + e.message); }
  setTimeout(() => { btn.disabled = false; btn.textContent = "⚡ 巡检"; }, 3000);
}

async function pauseProduct(pid) {
  await api("/api/products/pause?product_id=" + encodeURIComponent(pid), { method: "POST" });
  location.reload();
}

async function resumeProduct(pid) {
  await api("/api/products/resume?product_id=" + encodeURIComponent(pid), { method: "POST" });
  location.reload();
}

async function toggleDetail(pid) {
  const row = document.getElementById("detail-" + pid);
  if (!row.hidden) { row.hidden = true; return; }
  row.hidden = false;
  const box = row.firstElementChild;
  let s;
  try {
    s = await api("/api/products/series?product_id=" + encodeURIComponent(pid) + "&days=30");
  } catch (e) { box.textContent = "加载失败: " + e.message; return; }
  const numeric = (s.points || []).filter(pt => typeof pt.value === "number");
  const boxes = ['<div class="muted">metrics: ' + esc(s.metric) + " / 30 天</div>"];
  if (numeric.length >= 2) {
    boxes.push('<div id="chart-' + s.metric + '" style="height:220px"></div>');
  } else {
    const last = (s.points || []).slice(-3).reverse();
    boxes.push('<div class="muted">最近观测: ' +
      last.map(pt => fmtTime(pt.collected_at) + " → " + esc(pt.value)).join("；") + "</div>");
  }
  const alerts = await api("/api/alerts?days=30&product_id=" + encodeURIComponent(pid));
  boxes.push('<h2 style="margin:10px 0 6px;font-size:13px">最近告警</h2><table class="table"><tbody>' +
    (alerts.alerts.length ? alerts.alerts.map(a =>
      "<tr><td>" + fmtTime(a.created_at) + "</td><td>" + esc(a.alert_type) + "</td><td>" +
      sevBadge(a.severity) + "</td><td>" + esc(a.detail) + "</td></tr>").join("")
      : '<tr><td colspan="4" class="muted">无告警</td></tr>') + "</tbody></table>");
  box.innerHTML = boxes.join("");
  if (numeric.length >= 2) {
    const chart = echarts.init(box.querySelector("[id^=chart-]"));
    chart.setOption({
      tooltip: { trigger: "axis" },
      grid: { left: 50, right: 20, top: 16, bottom: 24 },
      xAxis: { type: "category" },
      yAxis: { type: "value" },
      series: [{
        name: s.metric, type: "line", data: numeric.map(pt => [pt.collected_at.slice(0, 16), pt.value]),
        markLine: s.baseline == null ? undefined : { data: [{ yAxis: s.baseline }], lineStyle: { type: "dashed" }, label: { formatter: "基线 " + s.baseline } },
      }],
    });
  }
  const onResize = () => chart && chart.resize();
  window.addEventListener("resize", onResize);
}

document.addEventListener("DOMContentLoaded", () => {
  loadProducts().catch(e => console.error(e));
  document.getElementById("btn-new-product").addEventListener("click", () => {
    const f = document.getElementById("register-form");
    f.hidden = !f.hidden;
  });
  document.getElementById("btn-save-product").addEventListener("click", async () => {
    const argsRaw = document.getElementById("reg-args").value.trim();
    let args = null;
    if (argsRaw) {
      try { args = JSON.parse(argsRaw); } catch (e) { document.getElementById("reg-error").textContent = "args 不是合法 JSON"; return; }
    }
    try {
      await api("/api/products", {
        method: "POST",
        body: JSON.stringify({
          product_id: document.getElementById("reg-id").value.trim(),
          source: document.getElementById("reg-source").value,
          metric: document.getElementById("reg-metric").value.trim(),
          args: args,
        }),
      });
      location.reload();
    } catch (e) { document.getElementById("reg-error").textContent = e.message; }
  });
});
```

`webapp/static/alerts.js`：

```javascript
// 告警页
async function loadPending() {
  const d = await api("/api/hitl/pending");
  const section = document.getElementById("hitl-section");
  section.hidden = d.pending.length === 0;
  section.innerHTML = "<b>待确认（" + d.pending.length + "）</b>" + pendingHtml(d.pending);
}

async function loadAlerts() {
  const q = new URLSearchParams({ days: document.getElementById("filter-days").value });
  const sev = document.getElementById("filter-severity").value;
  const pid = document.getElementById("filter-product").value.trim();
  if (sev) q.set("severity", sev);
  if (pid) q.set("product_id", pid);
  const d = await api("/api/alerts?" + q);
  document.getElementById("alerts-tbody").innerHTML = (d.alerts || []).map(a => {
    const notif = (a.notifications || []).map(n =>
      '<span class="badge ' + (n.success ? "ok" : "err") + '">' + esc(n.channel) + (n.success ? " ✓" : " ✗") + "</span>"
    ).join(" ") || '<span class="muted">未通知</span>';
    return "<tr><td>" + fmtTime(a.created_at) + "</td><td>" + esc(a.product_id) + "</td><td>" +
      esc(a.alert_type) + "</td><td>" + sevBadge(a.severity) + "</td><td>" + esc(a.detail) + "</td><td>" + notif + "</td></tr>";
  }).join("");
}

document.addEventListener("DOMContentLoaded", () => {
  loadPending().catch(e => console.error(e));
  loadAlerts().catch(e => console.error(e));
  document.getElementById("btn-refresh-alerts").addEventListener("click", () => {
    loadAlerts().catch(e => alert(e.message));
  });
  setInterval(() => loadPending().catch(() => {}), 10000);
});
```

`webapp/static/notifications.js`：

```javascript
// 通知页
async function loadNotifications() {
  const d = await api("/api/notifications?days=7");
  const s = d.summary;
  document.getElementById("notify-rate").textContent =
    s.success_rate == null ? "暂无" : (s.success_rate * 100).toFixed(1) + "%";
  document.getElementById("notify-count").textContent = s.successful + " / " + (s.total_attempts - s.successful);
  document.getElementById("notify-channels").textContent =
    Object.keys(s.by_channel || {}).map(c => c + " " + s.by_channel[c].sent + "✓" + s.by_channel[c].failed + "✗").join("，") || "暂无";
  document.getElementById("notifications-tbody").innerHTML = (d.logs || []).map(l =>
    "<tr><td>" + fmtTime(l.sent_at) + "</td><td>" + esc(l.product_id) + "</td><td>" + esc(l.channel) + "</td><td>" +
    '<span class="badge ' + (l.success ? "ok" : "err") + '">' + (l.success ? "✓ 已发送" : "✗ " + esc(l.error || "失败")) + "</span></td><td>" +
    esc((l.message || "").slice(0, 80)) + "</td></tr>").join("");
}

document.addEventListener("DOMContentLoaded", () => {
  loadNotifications().catch(e => console.error(e));
});
```

- [ ] **步骤 7：运行测试验证通过**

运行：`python -m pytest tests/test_webapp.py -v`
预期：全部 PASS。

- [ ] **步骤 8：浏览器冒烟（可选，由执行者验证）**

`python main.py --serve` 后浏览 http://127.0.0.1:8000 四页可渲染、侧边栏可切换。

- [ ] **步骤 9：Commit**

```bash
git add webapp/static/ tests/test_webapp.py
git commit -m "feat(web): frontend pages with ECharts and HITL polling"
```

---

## 任务 6：main.py --serve 与调度器接入

**文件：**
- 创建：`webapp/scheduler_web.py`
- 修改：`main.py`（+`--serve` 分支）
- 测试：`tests/test_webapp.py`（+scheduler 用例）

- [ ] **步骤 1：编写失败的测试**

在 `tests/test_webapp.py` 追加：

```python
def test_scheduler_web_registers_jobs(tmp_db):
    from tools.helpers import get_db
    get_db().upsert_product("ecommerce:P1", "ecommerce_demo", "price", {})
    from webapp.scheduler_web import build_web_scheduler
    runner = object()
    sched = build_web_scheduler(runner)
    jobs = sched.get_jobs()
    assert len(jobs) == 1
    assert jobs[0].id == "web-check-ecommerce-P1"
    sched.shutdown(wait=False)


def test_serve_flag_is_registered():
    import main
    args = main.parse_args()
    assert hasattr(args, "serve")
```

（若 `main.parse_args()` 无 `serve` 属性，第二个测试先失败。）

- [ ] **步骤 2：运行测试验证失败**

运行：`python -m pytest tests/test_webapp.py -k "scheduler_web or serve_flag" -v`
预期：FAIL（模块/属性不存在）。

- [ ] **步骤 3：实现 scheduler_web.py**

创建 `webapp/scheduler_web.py`：

```python
"""Web 模式调度器：每日 cron 产生的巡检经 TaskRunner 异步提交，
critical 告警统一进入 Web HITL 队列（与手动触发行为一致）。"""

from __future__ import annotations

import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

import config
from scheduler.job import build_check_task
from tools.helpers import get_db

logger = logging.getLogger(__name__)


def build_web_scheduler(runner) -> BackgroundScheduler:
    """构建并 start 一个后台调度器；无 active 产品时也启动（空任务）。"""
    scheduler = BackgroundScheduler()
    trigger = CronTrigger(hour=config.SCHEDULE_HOUR, minute=config.SCHEDULE_MINUTE)
    products = get_db().list_products(active_only=True)
    for p in products:
        task = build_check_task(p)
        scheduler.add_job(
            runner.submit_check,
            trigger=trigger,
            args=[task],
            id=f"web-check-{p['product_id'].replace('/', '-').replace(':', '-')}",
            replace_existing=True,
        )
    scheduler.start()
    logger.info(
        "Web scheduler started with %d job(s) at %02d:%02d",
        len(products), config.SCHEDULE_HOUR, config.SCHEDULE_MINUTE,
    )
    return scheduler
```

- [ ] **步骤 4：实现 main.py --serve**

在 `main.py` 的 `parse_args()` 中（`--approval-timeout` 参数之后）加：

```python
    parser.add_argument(
        "--serve",
        action="store_true",
        help="Start the web console: FastAPI UI + scheduler + HITL queue (localhost only)",
    )
```

在 `main()` 中（`if args.schedule:` 分支之前）加：

```python
    if args.serve:
        import logging

        import uvicorn

        if not config.OPENAI_API_KEY:
            print(
                "OPENAI_API_KEY is not set. Copy .env.example to .env and fill it in.",
                file=sys.stderr,
            )
            return 1
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
        from webapp.app import create_app

        app = create_app()
        print(f"Web console: http://{config.WEB_HOST}:{config.WEB_PORT}  (Ctrl+C to stop)")
        uvicorn.run(app, host=config.WEB_HOST, port=config.WEB_PORT)
        return 0
```

- [ ] **步骤 5：运行测试验证通过**

运行：`python -m pytest tests/test_webapp.py -v`
预期：全部 PASS（含 2 个新用例）。

- [ ] **步骤 6：手动冒烟（执行者验证）**

终端跑 `python main.py --serve`，应打印 Web console 地址、调度器日志；Ctrl+C 正常退出（不停留在半死的线程上）。

- [ ] **步骤 7：Commit**

```bash
git add webapp/scheduler_web.py main.py tests/test_webapp.py
git commit -m "feat(web): --serve entrypoint with background scheduler"
```

---

## 任务 7：HITL 端到端全链路测试

**文件：**
- 修改：`tests/test_webapp.py`（+全链路用例）

- [ ] **步骤 1：编写测试**

在 `tests/test_webapp.py` 追加：

```python
@pytest.fixture
def no_webhook(monkeypatch):
    monkeypatch.setattr("tools.notifier.config.FLYBOOK_WEBHOOK_URL", "")
    monkeypatch.setattr("tools.notifier.config.DINGTALK_WEBHOOK_URL", "")


def test_check_pending_approve_flow(client, no_webhook, tmp_db):
    """注册产品 → 触发巡检 → critical 中断进队列 → 浏览器 approve → 告警入库并通知。"""
    from test_agent_hitl import build_agent

    # 注入假 LLM：巡检必然创建一条 critical 告警
    client.app.state.runner._agent_factory = lambda: build_agent(
        [{"product_id": "ecommerce:H1", "severity": "critical",
          "detail": "价格暴跌", "alert_type": "price_drop"}]
    )
    client.post("/api/products", json={
        "product_id": "ecommerce:H1", "source": "ecommerce_demo", "metric": "price",
    })
    r = client.post("/api/products/check", params={"product_id": "ecommerce:H1"})
    assert r.json()["submitted"] is True

    # 轮询待确认队列
    token = None
    for _ in range(100):
        pend = client.get("/api/hitl/pending").json()["pending"]
        if pend:
            token = pend[0]["token"]
            break
        time.sleep(0.1)
    assert token, "巡检应在 HITL 门暂停"

    # 概览应显示待确认
    d = client.get("/api/overview").json()
    assert d["pending_count"] == 1

    # 浏览器 approve → run 恢复 → notify（webhook 未配置 → console fallback 落库）
    r = client.post(f"/api/hitl/{token}/decision", json={"decision": "approve"})
    assert r.status_code == 200
    from tools.helpers import get_db
    db = get_db()
    assert len(db.execute("SELECT * FROM alerts")) == 1
    logs = db.execute("SELECT * FROM notification_logs")
    assert any(row["channel"] == "console" and row["success"] == 1 for row in logs)
    assert db.eval_summary(7)["total_runs"] == 1
    assert client.get("/api/hitl/pending").json()["pending"] == []


def test_check_pending_reject_flow(client, no_webhook, tmp_db):
    from test_agent_hitl import build_agent

    client.app.state.runner._agent_factory = lambda: build_agent(
        [{"product_id": "ecommerce:H2", "severity": "critical",
          "detail": "价格暴跌", "alert_type": "price_drop"}]
    )
    client.post("/api/products", json={
        "product_id": "ecommerce:H2", "source": "ecommerce_demo", "metric": "price",
    })
    client.post("/api/products/check", params={"product_id": "ecommerce:H2"})
    token = None
    for _ in range(100):
        pend = client.get("/api/hitl/pending").json()["pending"]
        if pend:
            token = pend[0]["token"]
            break
        time.sleep(0.1)
    assert token
    r = client.post(f"/api/hitl/{token}/decision", json={"decision": "reject"})
    assert r.status_code == 200
    # 告警已入库但未通知（rejected 路径不发送）
    from tools.helpers import get_db
    db = get_db()
    assert len(db.execute("SELECT * FROM alerts")) == 1
    assert db.execute("SELECT * FROM notification_logs") == []
    # 重复决策 → 409/404（token 已消费）
    r = client.post(f"/api/hitl/{token}/decision", json={"decision": "reject"})
    assert r.status_code == 404


def test_hitl_timeout_auto_rejects(client, no_webhook, tmp_db, monkeypatch):
    """超时后 pending 被自动拒绝（resume(False)），队列清空。"""
    from test_agent_hitl import build_agent

    client.app.state.runner._agent_factory = lambda: build_agent(
        [{"product_id": "ecommerce:H3", "severity": "critical",
          "detail": "价格暴跌", "alert_type": "price_drop"}]
    )
    client.post("/api/products", json={
        "product_id": "ecommerce:H3", "source": "ecommerce_demo", "metric": "price",
    })
    client.post("/api/products/check", params={"product_id": "ecommerce:H3"})
    for _ in range(100):
        pend = client.get("/api/hitl/pending").json()["pending"]
        if pend:
            break
        time.sleep(0.1)
    from webapp.hitl import PendingRegistry
    expired = client.app.state.registry.expire_overdue()
    # 构造一个过期时刻：直接调用 expire_overdue(now=将来) 等效超时触发
    from datetime import datetime, timedelta
    expired2 = client.app.state.registry.expire_overdue(now=datetime.now() + timedelta(minutes=60))
    assert len(expired) == 1 or len(expired2) == 1
    assert client.get("/api/hitl/pending").json()["pending"] == []
```

在文件头部加 `import time`（若未加）。

- [ ] **步骤 2：运行测试**

运行：`python -m pytest tests/test_webapp.py -v`
预期：3 个全链路用例 PASS。若 `test_hitl_timeout_auto_rejects` 不稳定（依赖 100×0.1s 轮询），把轮询上限提高到 200 次。

- [ ] **步骤 3：全量回归**

运行：`python -m pytest -q`
预期：全部 PASS（原有 66 项 + 新增 ~30 项，~10s）。

- [ ] **步骤 4：Commit**

```bash
git add tests/test_webapp.py
git commit -m "test(web): end-to-end HITL approve/reject/timeout flows"
```

---

## 任务 8：文档更新

**文件：**
- 修改：`README.md`、`docs/usage-guide.md`、`CLAUDE.md`

- [ ] **步骤 1：README.md**

在「🚀 使用」代码块追加：

```bash
# Web 管理台（本地 127.0.0.1:8000）：看板/产品/告警/通知 + 浏览器内 HITL 确认
python main.py --serve
```

并在「项目结构」树中 `main.py` 行后加：

```
├── webapp/                  # Web 管理台（FastAPI 页面 + /api JSON + HITL 队列）
```

- [ ] **步骤 2：docs/usage-guide.md**

先通读该文件现有章节结构，按同样风格在「调度」相关章节后新增「Web 管理台」章节，内容：`python main.py --serve` 启动；4 个页面职责；注册/暂停/恢复产品、手动触发巡检、approve/reject 的 UI 位置；HITL 超时（默认 30 分钟，`HITL_TIMEOUT_MINUTES` 可调、自动拒绝）；仅本机访问（`WEB_HOST`/`WEB_PORT` 可调）。

- [ ] **步骤 3：CLAUDE.md**

在「架构」节「数据流」之后追加：

```
Web 管理台（webapp/，python main.py --serve）：
  UI 触发（手动/调度） → TaskRunner 线程池（每次巡检新建独立 Agent 实例，
  避开 resume() 绑定 _last_message 的互踩） → critical 中断登记 PendingRegistry
  （内存 + 超时 30min 自动 reject） → /api/hitl/pending 轮询 → approve/reject
  调 agent.resume() → notify 推送。含 product_id 的端点一律用 query 参数
  （uvicorn 会把 %2F 预解码为 /，路径参数不可靠）。调度器在 web 进程内为
  BackgroundScheduler（CLI --schedule 为 BlockingScheduler，行为不变）。
```

- [ ] **步骤 4：最终回归**

运行：`python -m pytest -q`
预期：全部 PASS。

- [ ] **步骤 5：Commit**

```bash
git add README.md docs/usage-guide.md CLAUDE.md
git commit -m "docs: web console usage and architecture"
```

---

## 验证清单（全部任务完成后）

- [ ] `python -m pytest -q` 全绿（原有 66 项 + 新增，无回归）
- [ ] `python main.py --serve` 启动 → http://127.0.0.1:8000 四页可用
- [ ] 注册产品 → 触发巡检（fake/真实）→ critical 出现在待确认 → approve 后告警页/通知页有记录
- [ ] 调度器日志正常、Ctrl+C 优雅退出
- [ ] `python main.py --check`（CLI）不受影响
