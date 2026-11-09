# 巡检结果可见性与有效性口径 实现计划

> **实施状态（2026-11-09 核对）：已交付。** 下方复选框是当时的实施过程记录，未勾选不代表功能缺失；真实完成度以 `docs/project-overview.md` 与 `python -m pytest` 为准。

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法跟踪进度。

**目标：** 让"点完巡检之后发生了什么"在控制台留痕，并让"巡检是否真的取到数据"成为可查询的口径。

**根因（已实测确认）：** Steam++.Accelerator 劫持 443 导致 `api.github.com` 证书验证失败 →
`collect_latest_release` 抛错 → LLM 按 prompt 规则 7 优雅结束 → `eval_runs` 记 `success=1`、
无 `raw_data`、无告警 → 控制台只显示 3 秒按钮文字，之后全无痕迹。

**设计与决策（已与用户确认）**

1. `eval_runs` 增加 `product_id` / `collection_ok` / `error_summary`；**`success` 语义不动**
   （= 流程未崩），真实口径是新列。
2. 采集成功与否从 transcript 解析 `collect_*` 工具返回（带 `error` 键即失败），确定性、无新依赖。
3. 概览页新增「最近巡检」面板，采集失败直接显示错误摘要。
4. `eval_summary` 补有效巡检口径，消除"100% 成功率"假象。
5. **采集失败不发 webhook 通知**（用户已确认）：告警通道只留给竞品异常。

**技术栈：** Python 3、SQLite、FastAPI + 原生 JS、pytest

**测试命令（重要）：** 本机 pytest 默认临时基目录不可写，**每条命令都必须带 `--basetemp`**：

```bash
.\.venv\Scripts\python.exe -m pytest <target> -v --basetemp=.pytest_tmp_checks_<task>
```

**已知既有失败（与本次无关，勿修）：** 6 个固定日期用例在 2026-09-14 已超出查询窗口
（`test_database.py::test_raw_data_roundtrip`、`test_baseline.py` 的 5 个）。

**关于 commit：** 项目 AGENTS.md 禁止自动 commit，提交由主控在获得用户许可后处理。

---

## 任务 1：存储层与迁移

**文件：**
- 修改：`storage/database.py`
- 修改：`tools/eval.py`
- 测试：`tests/test_database.py`

**关键点：`eval_runs` 是既有表，`CREATE TABLE IF NOT EXISTS` 不会给它加列，必须做加法迁移。**

- [ ] **步骤 1：编写失败的测试**

追加到 `tests/test_database.py`：

```python
def test_eval_migration_adds_columns_to_existing_db(tmp_path):
    """老库（无新列）打开后应被自动补列，而不是报错。"""
    import sqlite3

    legacy = tmp_path / "legacy.db"
    conn = sqlite3.connect(legacy)
    conn.execute(
        "CREATE TABLE eval_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "task TEXT NOT NULL, success INTEGER NOT NULL, error TEXT, "
        "tool_calls INTEGER NOT NULL, latency_ms INTEGER NOT NULL, "
        "created_at TEXT NOT NULL)"
    )
    conn.commit()
    conn.close()

    from storage.database import Database

    db = Database(str(legacy))
    cols = {r["name"] for r in db.execute("PRAGMA table_info(eval_runs)")}
    assert {"product_id", "collection_ok", "error_summary"} <= cols
    db.insert_eval_run(
        "t", True, None, 0, 10, product_id="github:a/b",
        collection_ok=False, error_summary="SSL CERTIFICATE_VERIFY_FAILED",
    )
    row = db.execute("SELECT * FROM eval_runs")[0]
    assert row["product_id"] == "github:a/b"
    assert row["collection_ok"] == 0
    assert row["error_summary"] == "SSL CERTIFICATE_VERIFY_FAILED"
    db.close()


def test_recent_eval_runs_returns_newest_first(tmp_db):
    for i in range(3):
        tmp_db.insert_eval_run(
            f"task{i}", True, None, 0, 100 + i, product_id=f"p{i}",
            collection_ok=(i != 1),
            error_summary=None if i != 1 else "boom",
        )
    rows = tmp_db.recent_eval_runs(days=7, limit=2)
    assert [r["product_id"] for r in rows] == ["p2", "p1"]
    assert rows[0]["collection_ok"] is True
    assert rows[1]["collection_ok"] is False
    assert rows[1]["error_summary"] == "boom"


def test_eval_summary_reports_collection_rate(tmp_db):
    tmp_db.insert_eval_run("a", True, None, 0, 10, product_id="p1", collection_ok=True)
    tmp_db.insert_eval_run("b", True, None, 0, 10, product_id="p2", collection_ok=False)
    tmp_db.insert_eval_run("c", True, None, 0, 10, product_id=None, collection_ok=None)
    s = tmp_db.eval_summary(7)
    assert s["total_runs"] == 3
    assert s["collection_runs"] == 2
    assert s["collection_ok_runs"] == 1
    assert s["collection_rate"] == 0.5
```

- [ ] **步骤 2：运行测试验证失败**

运行：`.\.venv\Scripts\python.exe -m pytest tests/test_database.py -k "migration or collection or recent_eval" -v --basetemp=.pytest_tmp_checks_task1`
预期：FAIL，`TypeError: insert_eval_run() got an unexpected keyword argument 'product_id'`

- [ ] **步骤 3：`_SCHEMA` 中给 `eval_runs` 补列**

把 `_SCHEMA` 里 `eval_runs` 的定义改为（新列追加在末尾）：

```sql
CREATE TABLE IF NOT EXISTS eval_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task TEXT NOT NULL,                -- task message (hashable task identity)
    success INTEGER NOT NULL,          -- 1 = completed without raising
    error TEXT,                        -- error message when failed
    tool_calls INTEGER NOT NULL,       -- number of tool calls in the run
    latency_ms INTEGER NOT NULL,       -- wall-clock run duration
    created_at TEXT NOT NULL,
    product_id TEXT,                   -- which monitored product this run covered
    collection_ok INTEGER,             -- 1 = at least one collect_* succeeded, 0 = all failed, NULL = n/a
    error_summary TEXT                 -- first collection/execution error text
);
```

- [ ] **步骤 4：加迁移方法并在 `__init__` 调用**

在 `Database.__init__` 的 `self._conn.executescript(_SCHEMA)` 之后、`self._conn.commit()` 之前插入：

```python
        self._migrate()
```

在 `execute()` 方法之前新增：

```python
    def _migrate(self) -> None:
        """Additive migrations for schema changes on pre-existing databases.

        CREATE TABLE IF NOT EXISTS never adds columns to an existing table,
        so new eval_runs columns must be added explicitly.
        """
        cols = {
            r["name"] for r in self._conn.execute("PRAGMA table_info(eval_runs)")
        }
        for name, ddl in (
            ("product_id", "TEXT"),
            ("collection_ok", "INTEGER"),
            ("error_summary", "TEXT"),
        ):
            if name not in cols:
                self._conn.execute(f"ALTER TABLE eval_runs ADD COLUMN {name} {ddl}")
```

注意此时 `row_factory` 已设为 `sqlite3.Row`，所以 `r["name"]` 可用。

- [ ] **步骤 5：扩展 `insert_eval_run`**

```python
    def insert_eval_run(
        self,
        task: str,
        success: bool,
        error: str | None,
        tool_calls: int,
        latency_ms: int,
        product_id: str | None = None,
        collection_ok: bool | None = None,
        error_summary: str | None = None,
    ) -> None:
        """Record one agent run for success-rate evaluation."""
        self.execute(
            "INSERT INTO eval_runs "
            "(task, success, error, tool_calls, latency_ms, created_at, "
            "product_id, collection_ok, error_summary) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                task,
                1 if success else 0,
                error,
                tool_calls,
                latency_ms,
                datetime.now().isoformat(timespec="seconds"),
                product_id,
                None if collection_ok is None else (1 if collection_ok else 0),
                error_summary,
            ),
        )
```

- [ ] **步骤 6：新增 `recent_eval_runs`，扩展 `eval_summary`**

在 `eval_summary` 之后新增：

```python
    def recent_eval_runs(self, days: int = 7, limit: int = 20) -> list[dict[str, Any]]:
        """Newest-first run records for the console's recent-checks panel."""
        rows = self.execute(
            "SELECT id, task, success, error, latency_ms, created_at, "
            "product_id, collection_ok, error_summary FROM eval_runs "
            "WHERE created_at >= ? ORDER BY id DESC LIMIT ?",
            (_iso_days_ago(days), limit),
        )
        for r in rows:
            if r["collection_ok"] is not None:
                r["collection_ok"] = bool(r["collection_ok"])
            r["success"] = bool(r["success"])
        return rows
```

把 `eval_summary` 的返回改为（分组查询部分不变）：

```python
        coll = self.execute(
            "SELECT collection_ok, COUNT(*) AS n FROM eval_runs "
            "WHERE created_at >= ? AND collection_ok IS NOT NULL "
            "GROUP BY collection_ok",
            (cutoff,),
        )
        coll_by = {r["collection_ok"]: r["n"] for r in coll}
        coll_total = sum(coll_by.values())
        coll_ok = coll_by.get(1, 0)
        return {
            "window_days": days,
            "total_runs": total,
            "success_runs": success_n,
            "success_rate": round(success_n / total, 4) if total else None,
            "avg_latency_ms": round(by_success.get(1, {}).get("avg_ms", 0) or 0),
            "max_latency_ms": by_success.get(1, {}).get("max_ms") or 0,
            "collection_runs": coll_total,
            "collection_ok_runs": coll_ok,
            "collection_rate": round(coll_ok / coll_total, 4) if coll_total else None,
        }
```

- [ ] **步骤 7：`tools/eval.py` 透传新字段**

`record_run` 签名增加三个可选参数并在函数体内透传：

```python
def record_run(
    task: str,
    success: bool,
    error: str | None = None,
    tool_calls: int = 0,
    latency_ms: int = 0,
    product_id: str | None = None,
    collection_ok: bool | None = None,
    error_summary: str | None = None,
) -> dict[str, Any]:
```

函数体：

```python
    helpers.get_db().insert_eval_run(
        task, success, error, tool_calls, latency_ms,
        product_id=product_id, collection_ok=collection_ok,
        error_summary=error_summary,
    )
    return {
        "recorded": True, "task": task, "success": success,
        "collection_ok": collection_ok,
    }
```

并更新 docstring 的 Args 段落，说明 `collection_ok` 的三种取值含义（True / False / None）。

- [ ] **步骤 8：运行测试验证通过**

运行：`.\.venv\Scripts\python.exe -m pytest tests/test_database.py tests/test_eval.py tests/test_agent_hitl.py -v --basetemp=.pytest_tmp_checks_task1`
预期：新增用例 PASS；`test_raw_data_roundtrip` 仍失败（已知既有问题）

- [ ] **步骤 9：Commit**

```bash
git add storage/database.py tools/eval.py tests/test_database.py
git commit -m "feat(eval): track collection outcome per run with additive migration"
```

**执行前需展示变更摘要并获得许可。**

---

## 任务 2：Agent 侧判定与透传

**文件：**
- 修改：`agent/core.py`
- 测试：`tests/test_explain_graph.py`

判定规则：遍历 transcript 中名字以 `collect_` 开头的工具调用与其返回值；返回 JSON 带
`error` 键即失败。**没有任何 `collect_*` 调用时返回 `(None, None)`**，表示无法判定
（例如自由任务），不参与采集成功率统计。

- [ ] **步骤 1：编写失败的测试**

追加到 `tests/test_explain_graph.py`：

```python
def test_collection_outcome_all_success():
    from agent.core import _collection_outcome

    messages = [
        {"role": "assistant", "tool_calls": [{"id": "c1", "function": {
            "name": "collect_latest_release", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1",
         "content": json.dumps({"product_id": "github:a/b", "value": "v1"})},
    ]
    assert _collection_outcome(messages) == (True, None)


def test_collection_outcome_all_failed_keeps_error():
    from agent.core import _collection_outcome

    messages = [
        {"role": "assistant", "tool_calls": [{"id": "c1", "function": {
            "name": "collect_latest_release", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1",
         "content": json.dumps({"error": "SSLError: CERTIFICATE_VERIFY_FAILED"})},
    ]
    ok, summary = _collection_outcome(messages)
    assert ok is False
    assert "CERTIFICATE_VERIFY_FAILED" in summary


def test_collection_outcome_mixed_is_success():
    from agent.core import _collection_outcome

    messages = [
        {"role": "assistant", "tool_calls": [{"id": "c1", "function": {
            "name": "collect_latest_release", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1",
         "content": json.dumps({"error": "boom"})},
        {"role": "assistant", "tool_calls": [{"id": "c2", "function": {
            "name": "collect_appstore_rating", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c2",
         "content": json.dumps({"value": 4.2})},
    ]
    assert _collection_outcome(messages) == (True, None)


def test_collection_outcome_without_collect_calls_is_unknown():
    from agent.core import _collection_outcome

    assert _collection_outcome([]) == (None, None)
    messages = [
        {"role": "assistant", "tool_calls": [{"id": "c1", "function": {
            "name": "get_baseline", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1",
         "content": json.dumps({"baseline_value": 1})},
    ]
    assert _collection_outcome(messages) == (None, None)


def test_run_records_collection_outcome(tmp_db, monkeypatch):
    """采集失败必须落到 eval_runs，而不是记成一次干净的成功。"""
    from agent import core

    agent = core.Agent.__new__(core.Agent)
    agent.model = "fake"
    agent.approval_provider = None
    captured = {}
    monkeypatch.setattr(core, "_collection_outcome", lambda msgs: (False, "boom"))
    monkeypatch.setattr(
        core.eval_tools, "record_run",
        lambda **kw: captured.update(kw) or {"recorded": True},
    )
    agent._record_eval(
        task="t", success=True, latency_ms=1, messages=[],
        product_id="github:a/b",
    )
    assert captured["collection_ok"] is False
    assert captured["error_summary"] == "boom"
    assert captured["product_id"] == "github:a/b"
```

- [ ] **步骤 2：运行测试验证失败**

运行：`.\.venv\Scripts\python.exe -m pytest tests/test_explain_graph.py -k "collection_outcome or records_collection" -v --basetemp=.pytest_tmp_checks_task2`
预期：FAIL，`ImportError: cannot import name '_collection_outcome'`

- [ ] **步骤 3：实现判定函数**

在 `agent/core.py` 的 `_build_tools()` 之前新增模块级常量与函数：

```python
_COLLECT_TOOL_PREFIX = "collect_"
_ERROR_SUMMARY_MAX = 500


def _collection_outcome(
    messages: list[dict[str, Any]],
) -> tuple[bool | None, str | None]:
    """Derive whether this run actually collected data, from the transcript.

    Returns (None, None) when the run made no collect_* call at all — those
    runs are excluded from the collection rate instead of being counted as
    failures. A collect_* result carrying an "error" key counts as failed,
    mirroring how _dispatch reports tool exceptions.
    """
    pending: dict[str, str] = {}
    results: list[str | None] = []
    for msg in messages:
        if msg.get("role") == "assistant":
            for call in msg.get("tool_calls") or []:
                name = (call.get("function") or {}).get("name") or ""
                if name.startswith(_COLLECT_TOOL_PREFIX):
                    pending[call.get("id")] = name
        elif msg.get("role") == "tool":
            if pending.pop(msg.get("tool_call_id"), None) is None:
                continue
            try:
                payload = json.loads(msg.get("content") or "{}")
            except json.JSONDecodeError:
                payload = {}
            error = payload.get("error") if isinstance(payload, dict) else None
            results.append(str(error) if error else None)

    if not results:
        return None, None
    errors = [e for e in results if e]
    if len(errors) == len(results):
        return False, errors[0][:_ERROR_SUMMARY_MAX]
    return True, None
```

- [ ] **步骤 4：把参数接进 `run()` 与 `_record_eval()`**

`run()` 签名改为：

```python
    def run(
        self, user_message: str, product_id: str | None = None
    ) -> tuple[str, list[dict[str, Any]]]:
```

`run()` 开头在 `self._last_message = user_message` 附近加：

```python
        self._product_id = product_id
```

异常路径的 `_record_eval` 调用补上 `product_id=product_id`；成功路径改为：

```python
        checkpoint = self.graph.get_state(config_dict)
        interrupted = bool(checkpoint and checkpoint.next)
        if not interrupted:
            # Completed without a pause — record the eval signal now.
            self._record_eval(
                task=user_message,
                success=True,
                latency_ms=latency_ms,
                messages=result.get("messages") or [],
                product_id=product_id,
            )
```

`resume()` 里的调用补上：

```python
            product_id=getattr(self, "_product_id", None),
            messages=result.get("messages") or [],
```

`_record_eval` 改为：

```python
    def _record_eval(
        self,
        task: str,
        success: bool,
        latency_ms: int,
        error: str | None = None,
        messages: list[dict[str, Any]] | None = None,
        product_id: str | None = None,
    ) -> None:
        """Record one completed run for success-rate evaluation."""
        collection_ok, error_summary = _collection_outcome(messages or [])
        eval_tools.record_run(
            task=task[:200],
            success=success,
            error=error,
            tool_calls=0,  # tool count tracked in _node_fetch_analyze
            latency_ms=latency_ms,
            product_id=product_id,
            collection_ok=collection_ok,
            error_summary=error_summary,
        )
```

- [ ] **步骤 5：运行测试验证通过**

运行：`.\.venv\Scripts\python.exe -m pytest tests/test_explain_graph.py tests/test_agent_hitl.py -v --basetemp=.pytest_tmp_checks_task2`
预期：PASS

- [ ] **步骤 6：Commit**

```bash
git add agent/core.py tests/test_explain_graph.py
git commit -m "feat(agent): record collection outcome and product id per run"
```

---

## 任务 3：Web 后端透传与最近巡检接口

**文件：**
- 修改：`webapp/hitl.py`、`webapp/api.py`
- 测试：`tests/test_webapp.py`

- [ ] **步骤 1：编写失败的测试**

追加到 `tests/test_webapp.py`：

```python
def test_overview_exposes_recent_checks(client, tmp_db):
    tmp_db.insert_eval_run(
        "task", True, None, 0, 1234, product_id="github:a/b",
        collection_ok=False, error_summary="SSL CERTIFICATE_VERIFY_FAILED",
    )
    d = client.get("/api/overview").json()
    checks = d["recent_checks"]
    assert checks[0]["product_id"] == "github:a/b"
    assert checks[0]["collection_ok"] is False
    assert "CERTIFICATE_VERIFY_FAILED" in checks[0]["error_summary"]
    assert checks[0]["latency_ms"] == 1234


def test_submit_check_passes_product_id(client, tmp_db):
    """立即巡检必须把 product_id 传给 agent.run。"""
    import time

    seen = {}

    class _StubAgent:
        def run(self, task, product_id=None):
            seen["product_id"] = product_id
            return "报告", []

    client.app.state.runner._agent_factory = lambda: _StubAgent()
    client.post("/api/products", json={
        "product_id": "ecommerce:H9", "source": "ecommerce_demo", "metric": "price",
    })
    client.post("/api/products/check", params={"product_id": "ecommerce:H9"})
    for _ in range(100):
        if seen:
            break
        time.sleep(0.05)
    assert seen.get("product_id") == "ecommerce:H9"
```

- [ ] **步骤 2：运行测试验证失败**

运行：`.\.venv\Scripts\python.exe -m pytest tests/test_webapp.py -k "recent_checks or passes_product_id" -v --basetemp=.pytest_tmp_checks_task3`
预期：FAIL，`KeyError: 'recent_checks'`

- [ ] **步骤 3：`TaskRunner` 透传 product_id**

`webapp/hitl.py` 的 `TaskRunner` 改为：

```python
    def submit_check(self, task: str, product_id: str | None = None):
        """异步提交一次巡检任务，返回 concurrent.futures.Future。"""
        with self._lock:
            self._running += 1
        future = self._executor.submit(self._run_once, task, product_id)
        future.add_done_callback(lambda f: self._finish(future))
        return future

    def _run_once(
        self, task: str, product_id: str | None = None
    ) -> list[dict[str, Any]]:
        agent = self._agent_factory()
        _answer, pending = agent.run(task, product_id=product_id)
        if pending:
            self.registry.add(agent, task, pending)
        return pending
```

`PendingRun` 数据类增加字段 `product_id: str | None = None`，`PendingRegistry.add()` 增加同名
可选参数并在构造时传入。

- [ ] **步骤 4：`api.py` 传参并暴露 recent_checks**

```python
@router.post("/products/check")
def check_product(product_id: str, request: Request):
    db = get_db()
    row = _find_product(db, product_id)
    if not row:
        raise HTTPException(404, f"产品不存在: {product_id}")
    _runner(request).submit_check(
        build_check_task(row), product_id=row["product_id"]
    )
    return {"submitted": True, "product_id": product_id}


@router.post("/check-all")
def check_all(request: Request):
    products = get_db().list_products(active_only=True)
    for p in products:
        _runner(request).submit_check(
            build_check_task(p), product_id=p["product_id"]
        )
    return {"submitted": len(products)}
```

`overview()` 的返回字典增加一行：

```python
        "recent_checks": db.recent_eval_runs(days=7, limit=10),
```

- [ ] **步骤 5：运行测试验证通过**

运行：`.\.venv\Scripts\python.exe -m pytest tests/test_webapp.py -v --basetemp=.pytest_tmp_checks_task3`
预期：PASS（含原有 webapp 用例）

- [ ] **步骤 6：Commit**

```bash
git add webapp/hitl.py webapp/api.py tests/test_webapp.py
git commit -m "feat(web): expose recent checks and pass product id to runs"
```

---

## 任务 4：控制台「最近巡检」面板

**文件：**
- 修改：`webapp/templates/dashboard.html`、`webapp/static/dashboard.js`、`webapp/static/app.css`

前端无 pytest 覆盖，用 `node --check` + 函数级冒烟验证。

- [ ] **步骤 1：模板加面板**

在 `webapp/templates/dashboard.html` 的 `recent-alerts` 面板之后追加：

```html
<div class="panel">
  <h2>最近巡检</h2>
  <table>
    <thead>
      <tr><th>时间</th><th>产品</th><th>结果</th><th>耗时</th><th>说明</th></tr>
    </thead>
    <tbody id="recent-checks"></tbody>
  </table>
</div>
```

先确认 `recent-alerts` 那个面板的实际标签结构（可能不是 `<div class="panel">`），
保持一致。

- [ ] **步骤 2：JS 渲染 + 提交后轮询**

在 `webapp/static/dashboard.js` 中新增：

```javascript
function checkResult(c) {
  if (c.collection_ok === false) return '<span class="badge critical">采集失败</span>';
  if (c.success === false) return '<span class="badge critical">异常</span>';
  if (c.collection_ok === true) return '<span class="badge info">正常</span>';
  return '<span class="badge warning">未判定</span>';
}
function renderChecks(checks) {
  document.getElementById("recent-checks").innerHTML = (checks || []).map(c =>
    "<tr><td>" + fmtTime(c.created_at) + "</td><td>" + esc(c.product_id || "-") +
    "</td><td>" + checkResult(c) + "</td><td>" + (c.latency_ms || 0) + " ms</td><td>" +
    esc(c.error_summary || c.error || "") + "</td></tr>"
  ).join("");
}
```

在 `loadOverview()` 里 `recent-alerts` 渲染之后加：

```javascript
  renderChecks(d.recent_checks);
```

把「立即巡检全部」按钮的处理器改为提交后轮询运行状态、结束再刷新面板：

```javascript
  document.getElementById("btn-check-all").addEventListener("click", async () => {
    const btn = document.getElementById("btn-check-all");
    btn.disabled = true;
    try {
      const r = await api("/api/check-all", { method: "POST" });
      btn.textContent = "已提交 " + r.submitted + " 个巡检";
      // 巡检在后台线程池里跑，轮询到 running 归零再刷新面板
      for (let i = 0; i < 40; i++) {
        await new Promise(res => setTimeout(res, 3000));
        const d = await api("/api/overview");
        renderChecks(d.recent_checks);
        if (!d.running) break;
      }
    } catch (e) { alert("触发失败: " + e.message); }
    btn.disabled = false;
    btn.textContent = "⚡ 立即巡检全部";
  });
```

- [ ] **步骤 3：样式**

在 `webapp/static/app.css` 中追加：

```css
#recent-checks td { font-size: 13px; }
#recent-checks td:last-child { max-width: 420px; overflow-wrap: anywhere; }
```

- [ ] **步骤 4：验证**

运行：`node --check webapp\static\dashboard.js`
预期：无输出、退出码 0

再用 Node 复跑三态渲染，确认采集失败显示"采集失败"、成功显示"正常"、异常显示"异常"：

```bash
node -e "
const fs=require('fs');
global.document={addEventListener:()=>{},getElementById:()=>({innerHTML:'',addEventListener:()=>{},style:{}})};
global.setInterval=()=>0; global.window={addEventListener:()=>{}};
eval(fs.readFileSync('webapp/static/app.js','utf8'));
eval(fs.readFileSync('webapp/static/dashboard.js','utf8'));
console.log(checkResult({collection_ok:false}));
console.log(checkResult({collection_ok:true,success:true}));
console.log(checkResult({success:false}));
console.log(checkResult({collection_ok:null,success:true}));
"
```

预期依次输出：采集失败徽章、正常徽章、异常徽章、未判定徽章。

- [ ] **步骤 5：Commit**

```bash
git add webapp/templates/dashboard.html webapp/static/dashboard.js webapp/static/app.css
git commit -m "feat(web): add recent checks panel to dashboard"
```

---

## 任务 5：文档与全量验证

**文件：** `README.md`

- [ ] **步骤 1：更新 README**

在 SQLite 数据表一节给 `eval_runs` 补上新列说明，并在设计亮点表补一行：巡检是否真正取到
数据由 `collection_ok` 单独记录，`success` 仅表示流程未崩，避免成功率虚高。

- [ ] **步骤 2：运行全量测试**

运行：`.\.venv\Scripts\python.exe -m pytest -q --basetemp=.pytest_tmp_checks_final`
预期：**无新增失败**。既有 6 个固定日期失败仍是唯一失败项（见文件头）。

- [ ] **步骤 3：真实闭环冒烟（环境恢复后做）**

退出 Steam++ 后运行一次真实巡检（Web 点「立即巡检全部」或 `python main.py --repo "django/django" --check`），
然后确认：

- `data/monitor.db` 的 `eval_runs` 最新一行 `product_id` 有值、`collection_ok=1`
- 控制台「最近巡检」显示"正常"

若 Steam++ 仍在运行，此步必然失败——这正是本特性要让它**可见**的场景，此时应看到
"采集失败"和证书错误摘要。

- [ ] **步骤 4：Commit**

```bash
git add README.md
git commit -m "docs: document collection outcome tracking"
```

---

## 自检记录

**需求覆盖**

| 需求 | 任务 |
| --- | --- |
| `eval_runs` 增列 + 老库迁移 | 1 |
| 采集成败从 transcript 判定 | 2 |
| `product_id` 全程透传 | 2、3 |
| `eval_summary` 真实口径 | 1 |
| 控制台「最近巡检」留痕 | 3、4 |
| 采集失败不推 webhook | 明确不做，无对应任务 |

**类型一致性**

- `insert_eval_run(..., product_id, collection_ok, error_summary)` ↔ `record_run(同名字段)` ↔ `_record_eval`
- `recent_eval_runs()` 把 `collection_ok` 归一为 `bool | None`，前端按三态渲染
- `_collection_outcome()` 返回 `(bool | None, str | None)`，与 `collection_ok` 的可空语义一致
- `TaskRunner.submit_check(task, product_id=None)` ↔ `Agent.run(user_message, product_id=None)`

**风险**

- 迁移在 `Database.__init__` 内同步执行，老库首次打开会做一次 `ALTER TABLE`；SQLite 加列是
  元数据操作、不重写数据，风险低，但不可回滚。
- `run()` 新增可选参数且默认 `None`，CLI（`main.py`）与调度器（`scheduler/job.py`）的调用点
  不受影响，只是这些路径的 `product_id` 暂为 NULL，不会出现在「最近巡检」的产品列里。
- 轮询循环最多 40 次 × 3 秒 = 2 分钟；超过则按钮已复位但面板不再自动刷新，手动刷新即可。
