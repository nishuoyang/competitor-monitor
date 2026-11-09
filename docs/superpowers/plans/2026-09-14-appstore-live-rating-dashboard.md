# App Store 实时评分折线图实现计划

> **实施状态（2026-11-09 核对）：已交付。** 下方复选框是当时的实施过程记录，未勾选不代表功能缺失；真实完成度以 `docs/project-overview.md` 与 `python -m pytest` 为准。

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [x]`）语法来跟踪进度。

**目标：** 在 Web 管理台新增独立 App Store 实时评分页，后台每 30 秒采集、分层保留、前端每 10 秒轮询并绘制多应用折线卡片，全流程不经过 Agent/LLM。

**架构：** 新增独立 `appstore_live` 服务层和 Web 专用 APScheduler；评分写入专用样本表与 5 分钟聚合表；FastAPI 提供确定性读写 API；前端复用本地 ECharts 进行增量更新。

**技术栈：** FastAPI、Jinja2、原生 JavaScript、ECharts 5、APScheduler、SQLite、pytest、Playwright。

---

## 文件结构

- 修改 `storage/database.py`：新增 App Store 实时表、CRUD、聚合与清理方法。
- 新增 `appstore_live/__init__.py`：包入口。
- 新增 `appstore_live/service.py`：输入解析、采集编排、降采样、清单和注册表同步。
- 新增 `webapp/appstore_scheduler.py`：30 秒任务和 5 分钟清理任务。
- 修改 `webapp/app.py`：生命周期接入 App Store 调度器和服务。
- 修改 `webapp/api.py`：App Store API。
- 修改 `webapp/pages.py`：新增 `/appstore` 页面。
- 新增 `webapp/templates/appstore.html`：页面骨架。
- 新增 `webapp/static/appstore.js`：轮询、卡片渲染和 ECharts 更新。
- 修改 `webapp/templates/base.html`：侧边栏入口。
- 修改 `webapp/static/app.css`：卡片网格和状态样式。
- 修改 `collectors/appstore_collector.py`：返回 `icon_url`。
- 新增 `tests/test_appstore_live.py`：服务、聚合和调度器测试。
- 修改 `tests/test_collectors.py`：App Store 元数据测试。
- 修改 `tests/test_webapp.py`：页面和 API 测试。
- 修改 `README.md`、`docs/workflow.md`、`docs/usage-guide.md`：使用说明。

## 任务 1：补充 App Store 应用图标

**文件：**
- 修改：`collectors/appstore_collector.py`
- 测试：`tests/test_collectors.py`

- [x] **步骤 1：编写失败测试**

在 `tests/test_collectors.py` 增加：

```python
def test_appstore_collector_returns_icon(monkeypatch):
    from collectors import appstore_collector as module

    monkeypatch.setattr(
        module.AppStoreCollector,
        "_get_json",
        lambda self, url: {
            "results": [{
                "averageUserRating": 4.5,
                "userRatingCount": 100,
                "trackName": "Demo App",
                "artworkUrl100": "https://example.com/icon.jpg",
            }]
        },
    )
    obs = module.AppStoreCollector().collect(app_id="123")

    assert obs["extras"]["icon_url"] == "https://example.com/icon.jpg"
```

- [x] **步骤 2：运行测试验证失败**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_collectors.py::test_appstore_collector_returns_icon -q
```

预期：FAIL，`KeyError: 'icon_url'`。

- [x] **步骤 3：编写最少实现代码**

在 `_observation` 后构造的 `obs["extras"]` 中增加：

```python
obs["extras"] = {
    "rating_count": results[0].get("userRatingCount"),
    "app_name": results[0].get("trackName"),
    "icon_url": results[0].get("artworkUrl100"),
}
```

- [x] **步骤 4：运行测试验证通过**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_collectors.py::test_appstore_collector_returns_icon -q
```

预期：PASS。

- [x] **检查点**

运行 `git diff --stat`，向用户展示变更和测试结果；按项目规则不自动 commit。

## 任务 2：新增 SQLite 表与持久化方法

**文件：**
- 修改：`storage/database.py`
- 测试：`tests/test_appstore_live.py`

- [x] **步骤 1：编写失败测试**

创建 `tests/test_appstore_live.py`：

```python
from __future__ import annotations


def test_appstore_schema_and_app_crud(tmp_db):
    tmp_db.upsert_appstore_app(
        app_id="414478124",
        country="cn",
        name="微信",
        icon_url="https://example.com/icon.jpg",
    )
    rows = tmp_db.list_appstore_apps(active_only=True)

    assert len(rows) == 1
    assert rows[0]["app_id"] == "414478124"
    assert rows[0]["name"] == "微信"

    tmp_db.deactivate_appstore_app("414478124")
    assert tmp_db.list_appstore_apps(active_only=True) == []
```

```python
def test_appstore_samples_and_rollups(tmp_db):
    tmp_db.upsert_appstore_app("1", "cn", "Demo", None)
    tmp_db.insert_appstore_sample("1", 4.0, 100, "2026-09-14T10:00:00")
    tmp_db.insert_appstore_sample("1", 5.0, 102, "2026-09-14T10:00:30")
    tmp_db.upsert_appstore_rollup("1", "2026-09-14T10:00:00", 4.0, 100)
    tmp_db.upsert_appstore_rollup("1", "2026-09-14T10:00:00", 5.0, 102)

    samples = tmp_db.query_appstore_samples("1", "2026-09-14T09:59:00")
    rollups = tmp_db.query_appstore_rollups("1", "2026-09-14T09:59:00")

    assert [r["rating"] for r in samples] == [4.0, 5.0]
    assert rollups[0]["avg_rating"] == 4.5
    assert rollups[0]["min_rating"] == 4.0
    assert rollups[0]["max_rating"] == 5.0
    assert rollups[0]["sample_count"] == 2
```

```python
def test_appstore_cleanup_removes_only_expired_rows(tmp_db):
    tmp_db.insert_appstore_sample("1", 4.0, 100, "2026-08-01T10:00:00")
    tmp_db.insert_appstore_sample("1", 4.1, 101, "2026-09-14T10:00:00")
    tmp_db.upsert_appstore_rollup("1", "2026-08-01T10:00:00", 4.0, 100)
    tmp_db.upsert_appstore_rollup("1", "2026-09-14T10:00:00", 4.1, 101)

    tmp_db.cleanup_appstore_history("2026-09-01T00:00:00", "2026-09-01T00:00:00")

    assert len(tmp_db.query_appstore_samples("1", "2000-01-01T00:00:00")) == 1
    assert len(tmp_db.query_appstore_rollups("1", "2000-01-01T00:00:00")) == 1
```

- [x] **步骤 2：运行测试验证失败**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_appstore_live.py -q
```

预期：FAIL，`Database` 缺少 `upsert_appstore_app`。

- [x] **步骤 3：编写最少实现代码**

在 `_SCHEMA` 的 `scheduler_settings` 表后追加：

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

CREATE TABLE IF NOT EXISTS appstore_rating_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_id TEXT NOT NULL,
    rating REAL NOT NULL,
    rating_count INTEGER,
    collected_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_appstore_samples_app_time
    ON appstore_rating_samples(app_id, collected_at);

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

在 `Database` 内新增：

```python
def upsert_appstore_app(
    self, app_id: str, country: str, name: str, icon_url: str | None
) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    self.execute(
        "INSERT INTO appstore_apps "
        "(app_id, country, name, icon_url, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (app_id) DO UPDATE SET "
        "country = excluded.country, name = excluded.name, "
        "icon_url = excluded.icon_url, active = 1, updated_at = excluded.updated_at",
        (app_id, country, name, icon_url, now, now),
    )


def list_appstore_apps(self, active_only: bool = True) -> list[dict[str, Any]]:
    where = "WHERE active = 1" if active_only else ""
    return self.execute(
        "SELECT app_id, country, name, icon_url, active, "
        "last_rating, last_rating_count, last_collected_at, "
        "last_error, last_error_at, created_at, updated_at "
        f"FROM appstore_apps {where} ORDER BY name, app_id"
    )


def get_appstore_app(self, app_id: str) -> dict[str, Any] | None:
    rows = self.execute(
        "SELECT * FROM appstore_apps WHERE app_id = ?", (app_id,)
    )
    return rows[0] if rows else None


def deactivate_appstore_app(self, app_id: str) -> None:
    self.execute(
        "UPDATE appstore_apps SET active = 0, updated_at = ? WHERE app_id = ?",
        (datetime.now().isoformat(timespec="seconds"), app_id),
    )
```

继续增加样本、聚合、状态和清理方法：

```python
def insert_appstore_sample(
    self, app_id: str, rating: float, rating_count: int | None, collected_at: str
) -> None:
    self.execute(
        "INSERT INTO appstore_rating_samples "
        "(app_id, rating, rating_count, collected_at) VALUES (?, ?, ?, ?)",
        (app_id, rating, rating_count, collected_at),
    )


def upsert_appstore_rollup(
    self,
    app_id: str,
    bucket_start: str,
    rating: float,
    rating_count: int | None,
) -> None:
    self.execute(
        "INSERT INTO appstore_rating_rollups "
        "(app_id, bucket_start, avg_rating, last_rating, min_rating, "
        "max_rating, last_rating_count, sample_count) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 1) "
        "ON CONFLICT (app_id, bucket_start) DO UPDATE SET "
        "avg_rating = "
        "(avg_rating * sample_count + excluded.avg_rating) / (sample_count + 1), "
        "last_rating = excluded.last_rating, "
        "min_rating = MIN(min_rating, excluded.min_rating), "
        "max_rating = MAX(max_rating, excluded.max_rating), "
        "last_rating_count = excluded.last_rating_count, "
        "sample_count = sample_count + 1",
        (app_id, bucket_start, rating, rating, rating, rating, rating_count),
    )


def mark_appstore_success(
    self,
    app_id: str,
    rating: float,
    rating_count: int | None,
    collected_at: str,
    name: str | None = None,
    icon_url: str | None = None,
) -> None:
    self.execute(
        "UPDATE appstore_apps SET last_rating = ?, last_rating_count = ?, "
        "last_collected_at = ?, last_error = NULL, last_error_at = NULL, "
        "name = COALESCE(?, name), icon_url = COALESCE(?, icon_url), "
        "updated_at = ? WHERE app_id = ?",
        (rating, rating_count, collected_at, name, icon_url, collected_at, app_id),
    )


def mark_appstore_error(self, app_id: str, error: str, at: str) -> None:
    self.execute(
        "UPDATE appstore_apps SET last_error = ?, last_error_at = ?, "
        "updated_at = ? WHERE app_id = ?",
        (error[:500], at, at, app_id),
    )
```

查询和清理方法：

```python
def query_appstore_samples(self, app_id: str, since: str) -> list[dict[str, Any]]:
    return self.execute(
        "SELECT app_id, rating, rating_count, collected_at FROM "
        "appstore_rating_samples WHERE app_id = ? AND collected_at >= ? "
        "ORDER BY collected_at ASC, id ASC",
        (app_id, since),
    )


def query_appstore_rollups(self, app_id: str, since: str) -> list[dict[str, Any]]:
    return self.execute(
        "SELECT app_id, bucket_start, avg_rating, last_rating, min_rating, "
        "max_rating, last_rating_count, sample_count FROM "
        "appstore_rating_rollups WHERE app_id = ? AND bucket_start >= ? "
        "ORDER BY bucket_start ASC",
        (app_id, since),
    )


def cleanup_appstore_history(self, sample_cutoff: str, rollup_cutoff: str) -> None:
    self.execute(
        "DELETE FROM appstore_rating_samples WHERE collected_at < ?",
        (sample_cutoff,),
    )
    self.execute(
        "DELETE FROM appstore_rating_rollups WHERE bucket_start < ?",
        (rollup_cutoff,),
    )
```

- [x] **步骤 4：运行测试验证通过**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_appstore_live.py -q
```

预期：PASS。

- [x] **检查点**

运行 `git diff --stat`，向用户展示变更和测试结果；按项目规则不自动 commit。

## 任务 3：输入解析与降采样

**文件：**
- 新增：`appstore_live/__init__.py`
- 新增：`appstore_live/service.py`
- 测试：`tests/test_appstore_live.py`

- [x] **步骤 1：编写失败测试**

增加：

```python
def test_parse_app_store_id_or_url():
    from appstore_live.service import parse_app_input

    assert parse_app_input("414478124") == "414478124"
    assert parse_app_input(
        "https://apps.apple.com/cn/app/wechat/id414478124"
    ) == "414478124"


def test_downsample_points_limits_to_300():
    from appstore_live.service import downsample_points

    points = [
        {"t": f"2026-09-14T10:{i:02d}:00", "rating": float(i), "rating_count": i}
        for i in range(60)
    ]
    result = downsample_points(points, max_points=10)

    assert len(result) <= 10
    assert result[-1]["rating_count"] == 59
```

- [x] **步骤 2：运行测试验证失败**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_appstore_live.py::test_parse_app_store_id_or_url tests\test_appstore_live.py::test_downsample_points_limits_to_300 -q
```

预期：FAIL，`appstore_live.service` 不存在。

- [x] **步骤 3：编写最少实现代码**

创建 `appstore_live/__init__.py`：

```python
"""App Store live rating collection and dashboard support."""
```

创建 `appstore_live/service.py` 的基础函数：

```python
from __future__ import annotations

import math
import re
from typing import Any

from collectors.base import CollectorError

_APP_ID_RE = re.compile(r"/id(\d+)(?:[/?]|$)", re.IGNORECASE)
_COUNTRY_RE = re.compile(r"^[a-z]{2}$")


class AppStoreInputError(ValueError):
    pass


def parse_app_input(value: str) -> str:
    text = (value or "").strip()
    if text.isascii() and text.isdigit():
        return text
    match = _APP_ID_RE.search(text)
    if match:
        return match.group(1)
    raise AppStoreInputError("请输入 Apple 数字 App ID 或合法 App Store 链接")


def normalize_country(country: str) -> str:
    value = (country or "").strip().lower()
    if not _COUNTRY_RE.fullmatch(value):
        raise AppStoreInputError("国家/地区必须是两位小写字母，如 cn / us")
    return value


def downsample_points(
    points: list[dict[str, Any]], max_points: int = 300
) -> list[dict[str, Any]]:
    if len(points) <= max_points:
        return points
    bucket_size = math.ceil(len(points) / max_points)
    out: list[dict[str, Any]] = []
    for start in range(0, len(points), bucket_size):
        bucket = points[start:start + bucket_size]
        ratings = [float(p["rating"]) for p in bucket]
        out.append({
            "t": bucket[0]["t"],
            "rating": round(sum(ratings) / len(ratings), 4),
            "rating_count": bucket[-1].get("rating_count"),
        })
    return out
```

- [x] **步骤 4：运行测试验证通过**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_appstore_live.py::test_parse_app_store_id_or_url tests\test_appstore_live.py::test_downsample_points_limits_to_300 -q
```

预期：PASS。

- [x] **检查点**

运行 `git diff --stat`，向用户展示变更和测试结果；按项目规则不自动 commit。

## 任务 4：App Store 实时服务

**文件：**
- 修改：`appstore_live/service.py`
- 测试：`tests/test_appstore_live.py`

- [x] **步骤 1：编写失败测试**

增加服务测试：

```python
class FakeCollector:
    def collect(self, app_id, country="cn"):
        return {
            "product_id": f"appstore:{app_id}",
            "metric": "rating",
            "value": 4.25,
            "collected_at": "2026-09-14T10:00:00",
            "extras": {
                "rating_count": 123,
                "app_name": "Demo App",
                "icon_url": "https://example.com/icon.jpg",
            },
        }


class FailingCollector:
    def collect(self, app_id, country="cn"):
        from collectors.base import CollectorError

        raise CollectorError("temporary upstream failure")


def test_collection_failure_preserves_history(tmp_db):
    from appstore_live.service import AppStoreLiveService

    service = AppStoreLiveService(db=tmp_db, collector=FakeCollector())
    service.add_app("123", "cn")
    service.collector = FailingCollector()

    try:
        service.collect_app("123")
    except Exception:
        pass

    app = service.get_app("123")
    assert app["last_error"] == "temporary upstream failure"
    assert len(tmp_db.query_appstore_samples("123", "2000-01-01T00:00:00")) == 1


def test_add_collect_and_remove_app(tmp_db):
    from appstore_live.service import AppStoreLiveService

    service = AppStoreLiveService(db=tmp_db, collector=FakeCollector())
    service.add_app("123", "cn")
    service.collect_app("123")

    app = service.get_app("123")
    assert app["name"] == "Demo App"
    assert app["last_rating"] == 4.25
    assert len(tmp_db.query_appstore_samples("123", "2026-01-01T00:00:00")) == 2

    service.remove_app("123")
    assert service.get_app("123")["active"] == 0


def test_sync_to_registry_is_idempotent(tmp_db):
    from appstore_live.service import AppStoreLiveService

    service = AppStoreLiveService(db=tmp_db, collector=FakeCollector())
    service.add_app("123", "cn")
    service.sync_to_registry("123")
    service.sync_to_registry("123")

    products = tmp_db.list_products(active_only=False)
    assert [p["product_id"] for p in products] == ["appstore:123"]
```

- [x] **步骤 2：运行测试验证失败**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_appstore_live.py -k "add_collect or sync_to_registry" -q
```

预期：FAIL，`AppStoreLiveService` 不存在。

- [x] **步骤 3：编写最少实现代码**

在 `appstore_live/service.py` 增加：

```python
from datetime import datetime, timedelta

from collectors.base import create_collector
from tools import helpers, registry as registry_tools

MAX_POINTS = 300
STALE_AFTER_SECONDS = 75
WINDOW_DELTAS = {
    "1h": timedelta(hours=1),
    "6h": timedelta(hours=6),
    "24h": timedelta(days=1),
    "7d": timedelta(days=7),
}


class AppStoreLiveService:
    def __init__(self, db=None, collector=None) -> None:
        self.db = db or helpers.get_db()
        self.collector = collector or create_collector("appstore")

    def get_app(self, app_id: str) -> dict[str, Any] | None:
        return self.db.get_appstore_app(app_id)

    def list_active_app_ids(self) -> list[str]:
        return [
            row["app_id"]
            for row in self.db.list_appstore_apps(active_only=True)
        ]

    def public_app(self, app: dict[str, Any]) -> dict[str, Any]:
        return {
            **app,
            "rating": app.get("last_rating"),
            "rating_count": app.get("last_rating_count"),
        }

    def add_app(self, value: str, country: str) -> dict[str, Any]:
        app_id = parse_app_input(value)
        country = normalize_country(country)
        obs = self.collector.collect(app_id=app_id, country=country)
        extras = obs.get("extras") or {}
        self.db.upsert_appstore_app(
            app_id, country, extras.get("app_name") or f"App {app_id}",
            extras.get("icon_url"),
        )
        self._persist_observation(app_id, obs)
        return self.public_app(self.get_app(app_id))

    def collect_app(self, app_id: str) -> dict[str, Any]:
        app = self.get_app(app_id)
        if not app or not app["active"]:
            raise CollectorError(f"App Store app is not active: {app_id}")
        try:
            obs = self.collector.collect(app_id=app_id, country=app["country"])
        except Exception as exc:
            now = datetime.now().isoformat(timespec="seconds")
            self.db.mark_appstore_error(app_id, str(exc), now)
            raise
        self._persist_observation(app_id, obs)
        return obs

    def _persist_observation(self, app_id: str, obs: dict[str, Any]) -> None:
        collected_at = obs["collected_at"]
        rating = float(obs["value"])
        count = (obs.get("extras") or {}).get("rating_count")
        self.db.insert_appstore_sample(app_id, rating, count, collected_at)
        bucket_start = _bucket_start(collected_at)
        self.db.upsert_appstore_rollup(app_id, bucket_start, rating, count)
        extras = obs.get("extras") or {}
        self.db.mark_appstore_success(
            app_id,
            rating,
            count,
            collected_at,
            extras.get("app_name"),
            extras.get("icon_url"),
        )

    def remove_app(self, app_id: str) -> None:
        self.db.deactivate_appstore_app(app_id)

    def sync_to_registry(self, app_id: str) -> dict[str, Any]:
        app = self.get_app(app_id)
        if not app:
            raise CollectorError(f"App Store app not found: {app_id}")
        return registry_tools.register_product(
            f"appstore:{app_id}", "appstore", "rating",
            {"app_id": app_id, "country": app["country"]},
        )
```

增加桶辅助函数：

```python
def _bucket_start(iso_value: str) -> str:
    dt = datetime.fromisoformat(iso_value)
    minute = (dt.minute // 5) * 5
    return dt.replace(minute=minute, second=0, microsecond=0).isoformat(
        timespec="seconds"
    )
```

- [x] **步骤 4：运行测试验证通过**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_appstore_live.py -k "add_collect or sync_to_registry" -q
```

预期：PASS。

- [x] **检查点**

运行 `git diff --stat`，向用户展示变更和测试结果；按项目规则不自动 commit。

## 任务 5：概览查询与降采样

**文件：**
- 修改：`appstore_live/service.py`
- 测试：`tests/test_appstore_live.py`

- [x] **步骤 1：编写失败测试**

增加：

```python
def test_overview_uses_window_and_returns_latest(tmp_db):
    from appstore_live.service import AppStoreLiveService

    service = AppStoreLiveService(db=tmp_db, collector=FakeCollector())
    service.add_app("123", "cn")
    overview = service.build_overview("1h")

    assert overview["window"] == "1h"
    assert overview["apps"][0]["app_id"] == "123"
    assert overview["apps"][0]["points"][0]["rating"] == 4.25
    assert len(overview["apps"][0]["points"]) <= 300
```

- [x] **步骤 2：运行测试验证失败**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_appstore_live.py::test_overview_uses_window_and_returns_latest -q
```

预期：FAIL，`build_overview` 不存在。

- [x] **步骤 3：编写最少实现代码**

增加：

```python
def build_overview(self, window: str = "1h") -> dict[str, Any]:
    if window not in WINDOW_DELTAS:
        raise CollectorError(f"Unsupported window: {window}")
    now = datetime.now()
    since = (now - WINDOW_DELTAS[window]).isoformat(timespec="seconds")
    apps = []
    for app in self.db.list_appstore_apps(active_only=True):
        if window in ("1h", "6h"):
            raw = self.db.query_appstore_samples(app["app_id"], since)
            source = [
                {
                    "t": row["collected_at"],
                    "rating": row["rating"],
                    "rating_count": row["rating_count"],
                }
                for row in raw
            ]
        else:
            raw = self.db.query_appstore_rollups(app["app_id"], since)
            source = [
                {
                    "t": row["bucket_start"],
                    "rating": row["last_rating"],
                    "rating_count": row["last_rating_count"],
                }
                for row in raw
            ]
        points = downsample_points(source, MAX_POINTS)
        change = None
        if len(points) >= 2:
            change = round(points[-1]["rating"] - points[0]["rating"], 4)
        apps.append({
            **self.public_app(app),
            "change": change,
            "stale": _is_stale(app.get("last_collected_at"), now),
            "points": points,
        })
    return {"window": window, "apps": apps}


def _is_stale(last_collected_at: str | None, now: datetime) -> bool:
    if not last_collected_at:
        return True
    delta = now - datetime.fromisoformat(last_collected_at)
    return delta.total_seconds() > STALE_AFTER_SECONDS
```

- [x] **步骤 4：运行测试验证通过**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_appstore_live.py::test_overview_uses_window_and_returns_latest -q
```

预期：PASS。

- [x] **检查点**

运行 `git diff --stat`，向用户展示变更和测试结果；按项目规则不自动 commit。

## 任务 6：独立 30 秒调度器

**文件：**
- 新增：`webapp/appstore_scheduler.py`
- 测试：`tests/test_appstore_live.py`

- [x] **步骤 1：编写失败测试**

增加：

```python
def test_appstore_scheduler_registers_and_removes_jobs(tmp_db):
    from appstore_live.service import AppStoreLiveService
    from webapp.appstore_scheduler import AppStoreLiveScheduler

    service = AppStoreLiveService(db=tmp_db, collector=FakeCollector())
    service.add_app("123", "cn")
    scheduler = AppStoreLiveScheduler(service)
    scheduler.reload_jobs()

    jobs = scheduler.scheduler.get_jobs()
    assert any(job.id == "appstore-live-123" for job in jobs)
    assert any(job.id == "appstore-cleanup" for job in jobs)
    scheduler.scheduler.remove_all_jobs()
```

- [x] **步骤 2：运行测试验证失败**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_appstore_live.py::test_appstore_scheduler_registers_and_removes_jobs -q
```

预期：FAIL，`AppStoreLiveScheduler` 不存在。

- [x] **步骤 3：编写最少实现代码**

创建 `webapp/appstore_scheduler.py`：

```python
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

logger = logging.getLogger(__name__)


class AppStoreLiveScheduler:
    def __init__(self, service, interval_seconds: int = 30) -> None:
        self.service = service
        self.interval_seconds = interval_seconds
        self.scheduler = BackgroundScheduler()

    def start(self) -> None:
        self.scheduler.start()
        self.reload_jobs()

    def reload_jobs(self) -> None:
        self.scheduler.remove_all_jobs()
        for app_id in self.service.list_active_app_ids():
            self._add_app_job(app_id)
        self._add_cleanup_job()

    def _add_app_job(self, app_id: str) -> None:
        self.scheduler.add_job(
            self._collect,
            trigger=IntervalTrigger(seconds=self.interval_seconds, jitter=2),
            args=[app_id],
            id=f"appstore-live-{app_id}",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=15,
        )

    def _add_cleanup_job(self) -> None:
        self.scheduler.add_job(
            self._cleanup,
            trigger=IntervalTrigger(minutes=5),
            id="appstore-cleanup",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )

    def _collect(self, app_id: str) -> None:
        try:
            self.service.collect_app(app_id)
        except Exception:
            logger.exception("App Store live collection failed: %s", app_id)

    def _cleanup(self) -> None:
        now = datetime.now()
        self.service.db.cleanup_appstore_history(
            (now - timedelta(hours=24)).isoformat(timespec="seconds"),
            (now - timedelta(days=30)).isoformat(timespec="seconds"),
        )

    def shutdown(self) -> None:
        self.scheduler.shutdown(wait=False)
```

- [x] **步骤 4：运行测试验证通过**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_appstore_live.py::test_appstore_scheduler_registers_and_removes_jobs -q
```

预期：PASS。

- [x] **检查点**

运行 `git diff --stat`，向用户展示变更和测试结果；按项目规则不自动 commit。

## 任务 7：Web 生命周期与 API

**文件：**
- 修改：`webapp/app.py`
- 修改：`webapp/api.py`
- 测试：`tests/test_webapp.py`

- [x] **步骤 1：编写失败测试**

在 `tests/test_webapp.py` 增加：

```python
def test_appstore_api_add_remove_and_overview(client, tmp_db, monkeypatch):
    from collectors import appstore_collector as module

    monkeypatch.setattr(
        module.AppStoreCollector,
        "_get_json",
        lambda self, url: {
            "results": [{
                "averageUserRating": 4.2,
                "userRatingCount": 100,
                "trackName": "Demo App",
                "artworkUrl100": "https://example.com/icon.jpg",
            }]
        },
    )
    r = client.post("/api/appstore/apps", json={"input": "123", "country": "cn"})
    assert r.status_code == 200
    assert client.post(
        "/api/appstore/apps", json={"input": "not-an-id", "country": "cn"}
    ).status_code == 400

    apps = client.get("/api/appstore/apps").json()["apps"]
    assert apps[0]["app_id"] == "123"
    assert apps[0]["name"] == "Demo App"

    overview = client.get("/api/appstore/overview", params={"window": "1h"}).json()
    assert overview["apps"][0]["rating"] == 4.2

    r = client.post("/api/appstore/apps/register", params={"app_id": "123"})
    assert r.status_code == 200
    assert tmp_db.list_products(active_only=False)[0]["product_id"] == "appstore:123"

    r = client.post("/api/appstore/apps/remove", params={"app_id": "123"})
    assert r.status_code == 200
```

- [x] **步骤 2：运行测试验证失败**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_webapp.py::test_appstore_api_add_remove_and_overview -q
```

预期：FAIL，`/api/appstore/apps` 返回 404。

- [x] **步骤 3：编写最少实现代码**

在 `webapp/app.py` 引入：

```python
from appstore_live.service import AppStoreLiveService
from webapp.appstore_scheduler import AppStoreLiveScheduler
```

在 `create_app()` 创建服务：

```python
appstore_service = AppStoreLiveService()
appstore_scheduler = AppStoreLiveScheduler(appstore_service)
app.state.appstore_service = appstore_service
app.state.appstore_scheduler = None
```

在 lifespan 中启动和关闭：

```python
@asynccontextmanager
async def lifespan(app: FastAPI):
    registry.start_timeout_loop()
    scheduler = None
    if scheduler_enabled:
        from webapp.scheduler_web import start_scheduler

        scheduler = start_scheduler(app.state.runner)
        app.state.scheduler = scheduler
        appstore_scheduler.start()
        app.state.appstore_scheduler = appstore_scheduler
    yield
    if app.state.appstore_scheduler is not None:
        app.state.appstore_scheduler.shutdown()
        app.state.appstore_scheduler = None
    if scheduler is not None:
        scheduler.shutdown(wait=False)
        app.state.scheduler = None
    registry.stop_timeout_loop()
```

在 `webapp/api.py` 增加导入、依赖和模型：

```python
from appstore_live.service import AppStoreInputError


class AppStoreAppCreate(BaseModel):
    input: str = Field(min_length=1)
    country: str = "cn"


def _appstore_service(request: Request):
    return request.app.state.appstore_service


def _appstore_scheduler(request: Request):
    return request.app.state.appstore_scheduler
```

增加端点：

```python
@router.get("/appstore/apps")
def appstore_apps(request: Request):
    service = _appstore_service(request)
    registered = {
        row["product_id"]
        for row in get_db().list_products(active_only=False)
    }
    apps = [
        service.public_app(app)
        for app in service.db.list_appstore_apps(active_only=True)
    ]
    scheduler = _appstore_scheduler(request)
    for app in apps:
        app["registered"] = f"appstore:{app['app_id']}" in registered
        app["scheduler_running"] = bool(
            scheduler and scheduler.scheduler.get_job(f"appstore-live-{app['app_id']}")
        )
    return {"apps": apps, "count": len(apps)}


@router.post("/appstore/apps")
def appstore_add(body: AppStoreAppCreate, request: Request):
    try:
        app = _appstore_service(request).add_app(body.input, body.country)
    except AppStoreInputError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc
    scheduler = _appstore_scheduler(request)
    if scheduler is not None:
        scheduler.reload_jobs()
    return app


@router.post("/appstore/apps/remove")
def appstore_remove(app_id: str, request: Request):
    service = _appstore_service(request)
    if not service.get_app(app_id):
        raise HTTPException(404, f"App Store app not found: {app_id}")
    service.remove_app(app_id)
    scheduler = _appstore_scheduler(request)
    if scheduler is not None:
        scheduler.reload_jobs()
    return {"removed": True, "app_id": app_id}


@router.post("/appstore/apps/register")
def appstore_register(app_id: str, request: Request):
    try:
        return _appstore_service(request).sync_to_registry(app_id)
    except Exception as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/appstore/overview")
def appstore_overview(request: Request, window: str = "1h"):
    try:
        data = _appstore_service(request).build_overview(window)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    scheduler = _appstore_scheduler(request)
    data["refresh_seconds"] = 10
    data["collection_seconds"] = 30
    data["scheduler"] = {
        "running": bool(scheduler and scheduler.scheduler.running),
        "next_run_at": None,
    }
    return data
```

- [x] **步骤 4：运行测试验证通过**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_webapp.py::test_appstore_api_add_remove_and_overview -q
```

预期：PASS。

- [x] **检查点**

运行 `git diff --stat`，向用户展示变更和测试结果；按项目规则不自动 commit。

## 任务 8：App Store 页面与折线卡片

**文件：**
- 修改：`webapp/pages.py`
- 新增：`webapp/templates/appstore.html`
- 新增：`webapp/static/appstore.js`
- 修改：`webapp/templates/base.html`
- 修改：`webapp/static/app.css`
- 测试：`tests/test_webapp.py`

- [x] **步骤 1：编写失败测试**

增加：

```python
def test_appstore_page_renders(client):
    page = client.get("/appstore")
    assert page.status_code == 200
    assert "appstore-grid" in page.text
    assert "appstore-window" in page.text
    assert "btn-add-appstore" in page.text
    assert "appstore.js" in page.text
```

- [x] **步骤 2：运行测试验证失败**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_webapp.py::test_appstore_page_renders -q
```

预期：FAIL，`/appstore` 返回 404。

- [x] **步骤 3：编写最少实现代码**

在 `webapp/pages.py` 增加：

```python
@router.get("/appstore", response_class=HTMLResponse)
def appstore(request: Request):
    return _render(request, "appstore.html", "appstore")
```

在 `base.html` 导航中增加：

```html
<a href="/appstore" class="{{ 'active' if active == 'appstore' else '' }}">App Store</a>
```

创建 `webapp/templates/appstore.html`：

```html
{% extends "base.html" %}
{% block content %}
<div class="page-head">
  <div>
    <h1>App Store 实时评分</h1>
    <p class="muted" id="appstore-status">加载中…</p>
  </div>
  <button class="btn primary" id="btn-add-appstore">添加应用</button>
</div>
<div id="appstore-add-form" class="panel" hidden>
  <div class="form-grid">
    <input id="appstore-input" type="text" placeholder="App Store 链接或数字 App ID">
    <input id="appstore-country" type="text" value="cn" placeholder="国家/地区，如 cn / us">
    <button class="btn primary" id="btn-save-appstore">保存</button>
  </div>
  <p class="muted" id="appstore-error" style="color:#dc2626"></p>
</div>
<div class="panel">
  <div class="segmented" id="appstore-window">
    <button class="active" data-window="1h">1h</button>
    <button data-window="6h">6h</button>
    <button data-window="24h">24h</button>
    <button data-window="7d">7d</button>
  </div>
</div>
<div id="appstore-grid" class="appstore-grid"></div>
{% endblock %}
{% block scripts %}
<script src="/static/vendor/echarts.min.js"></script>
<script src="/static/appstore.js"></script>
{% endblock %}
```

在 `app.css` 增加：

```css
.appstore-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}
.appstore-card {
  background: var(--panel);
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 13px;
  min-width: 0;
}
.appstore-card-head { display: flex; align-items: center; gap: 10px; }
.appstore-icon { width: 38px; height: 38px; border-radius: 8px; object-fit: cover; background: #e2e8f0; }
.appstore-chart { width: 100%; height: 180px; margin-top: 10px; }
.appstore-actions { display: flex; justify-content: space-between; margin-top: 10px; }
@media (max-width: 1100px) {
  .appstore-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 700px) {
  .appstore-grid { grid-template-columns: 1fr; }
}
```

创建 `webapp/static/appstore.js`：

```javascript
let appstoreWindow = "1h";
const appstoreCharts = new Map();
const appstorePending = new Map();
const appstoreObserver = new IntersectionObserver(entries => {
  for (const entry of entries) {
    if (!entry.isIntersecting) continue;
    const app = appstorePending.get(entry.target.dataset.appId);
    if (app) ensureAppstoreChart(app);
    appstoreObserver.unobserve(entry.target);
  }
}, { rootMargin: "120px" });

async function loadAppstore() {
  const data = await api("/api/appstore/overview?window=" + appstoreWindow);
  document.getElementById("appstore-status").textContent =
    "30 秒采集 · 10 秒刷新 · " + data.apps.length + " 个应用";
  renderAppstoreCards(data.apps);
}

function renderAppstoreCards(apps) {
  const grid = document.getElementById("appstore-grid");
  const existing = new Set(apps.map(app => app.app_id));
  for (const card of [...grid.querySelectorAll(".appstore-card")]) {
    const appId = card.dataset.appId;
    if (existing.has(appId)) continue;
    appstoreObserver.unobserve(card);
    appstorePending.delete(appId);
    const chart = appstoreCharts.get(appId);
    if (chart) chart.dispose();
    appstoreCharts.delete(appId);
    card.remove();
  }
  if (!apps.length) {
    grid.innerHTML = '<div id="appstore-empty" class="panel muted">还没有应用，点击右上角添加。</div>';
    return;
  }
  if (document.getElementById("appstore-empty")) {
    grid.innerHTML = "";
  }
  for (const app of apps) {
    if (!document.getElementById("appstore-card-" + app.app_id)) {
      grid.insertAdjacentHTML("beforeend", appstoreCardHtml(app));
    }
  }
  for (const app of apps) updateAppstoreCard(app);
}

function appstoreCardHtml(app) {
  return `
    <div class="appstore-card" data-app-id="${esc(app.app_id)}" id="appstore-card-${esc(app.app_id)}">
      <div class="appstore-card-head">
        <img class="appstore-icon" src="${esc(app.icon_url || '')}" alt="">
        <div style="min-width:0;flex:1">
          <b>${esc(app.name)}</b>
          <div class="muted">${esc(app.country)} · app ${esc(app.app_id)}</div>
        </div>
        <span class="badge info" data-status></span>
      </div>
      <div style="display:flex;align-items:baseline;gap:8px;margin-top:12px">
        <b style="font-size:27px" data-rating>-</b>
        <span class="muted" data-change></span>
      </div>
      <div class="muted" data-meta></div>
      <div class="appstore-chart" id="appstore-chart-${esc(app.app_id)}"></div>
      <div class="appstore-actions">
        <button class="btn" data-register>加入注册表</button>
        <button class="btn danger" data-remove>移除</button>
      </div>
    </div>`;
}

function updateAppstoreCard(app) {
  const card = document.getElementById("appstore-card-" + app.app_id);
  card.querySelector("[data-rating]").textContent =
    app.rating == null ? "-" : Number(app.rating).toFixed(2);
  card.querySelector("[data-change]").textContent =
    app.change == null ? "等待更多数据" :
    (app.change >= 0 ? "+" : "") + app.change.toFixed(2);
  card.querySelector("[data-meta]").textContent =
    (app.rating_count || 0) + " 评分 · " + fmtTime(app.last_collected_at);
  const status = card.querySelector("[data-status]");
  status.textContent = app.last_error ? "异常" : app.stale ? "延迟" : "最新";
  status.className = "badge " +
    (app.last_error ? "err" : app.stale ? "warning" : "ok");
  const register = card.querySelector("[data-register]");
  register.disabled = app.registered;
  register.textContent = app.registered ? "已加入注册表" : "加入注册表";
  register.onclick = async () => {
    await api(
      "/api/appstore/apps/register?app_id=" + encodeURIComponent(app.app_id),
      { method: "POST" }
    );
    await loadAppstore();
  };
  card.querySelector("[data-remove]").onclick = async () => {
    await api(
      "/api/appstore/apps/remove?app_id=" + encodeURIComponent(app.app_id),
      { method: "POST" }
    );
    await loadAppstore();
  };
  appstorePending.set(app.app_id, app);
  const chart = appstoreCharts.get(app.app_id);
  const enoughPoints = (app.points || []).length >= 2;
  if (chart && enoughPoints) ensureAppstoreChart(app);
  else if (chart) chart.clear();
  else if (enoughPoints && !card.dataset.observed) {
    card.dataset.observed = "1";
    appstoreObserver.observe(card);
  }
}

function ensureAppstoreChart(app) {
  const card = document.getElementById("appstore-card-" + app.app_id);
  if (!card) return;
  let chart = appstoreCharts.get(app.app_id);
  if (!chart) {
    chart = echarts.init(document.getElementById("appstore-chart-" + app.app_id));
    appstoreCharts.set(app.app_id, chart);
  }
  chart.setOption({
    tooltip: { trigger: "axis" },
    grid: { left: 38, right: 8, top: 10, bottom: 24 },
    xAxis: { type: "category", data: app.points.map(p => p.t.slice(11, 16)) },
    yAxis: { type: "value", min: 0, max: 5 },
    series: [{
      type: "line",
      showSymbol: false,
      data: app.points.map(p => p.rating),
    }],
  });
}

async function safeLoadAppstore() {
  try {
    await loadAppstore();
  } catch (error) {
    document.getElementById("appstore-status").textContent =
      "连接失败，保留上次数据";
  }
}

document.addEventListener("DOMContentLoaded", () => {
  safeLoadAppstore();
  setInterval(safeLoadAppstore, 10000);
  document.getElementById("btn-add-appstore").onclick = () => {
    const form = document.getElementById("appstore-add-form");
    form.hidden = !form.hidden;
  };
  document.getElementById("btn-save-appstore").onclick = async () => {
    try {
      await api("/api/appstore/apps", {
        method: "POST",
        body: JSON.stringify({
          input: document.getElementById("appstore-input").value,
          country: document.getElementById("appstore-country").value,
        }),
      });
      document.getElementById("appstore-add-form").hidden = true;
      await loadAppstore();
    } catch (e) {
      document.getElementById("appstore-error").textContent = e.message;
    }
  };
  document.getElementById("appstore-window").onclick = async event => {
    if (!event.target.dataset.window) return;
    appstoreWindow = event.target.dataset.window;
    for (const btn of event.currentTarget.children) {
      btn.classList.toggle("active", btn === event.target);
    }
    await loadAppstore();
  };
  window.addEventListener("resize", () => {
    for (const chart of appstoreCharts.values()) chart.resize();
  });
});
```

- [x] **步骤 4：运行测试验证通过**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_webapp.py::test_appstore_page_renders tests\test_webapp.py::test_appstore_api_add_remove_and_overview -q
```

预期：PASS。

- [x] **检查点**

运行 `git diff --stat`，向用户展示变更和测试结果；按项目规则不自动 commit。

## 任务 9：Playwright 实机验证

**文件：**
- 无生产文件变更。

- [x] **步骤 1：启动 Web 服务**

运行：

```powershell
.\.venv\Scripts\python.exe main.py --serve
```

预期：输出 `Web console: http://127.0.0.1:8000`。

- [x] **步骤 2：打开 App Store 页面**

使用 Playwright 访问 `http://127.0.0.1:8000/appstore`，确认：

- 桌面宽度 1440px 时卡片网格为 3 列。
- 移动宽度 390px 时卡片网格为 1 列。
- 空状态存在。

- [x] **步骤 3：添加公开 App 并验证图表**

使用 `414478124`、`cn` 添加应用，等待一次采集，确认：

- 卡片出现应用名称和图标。
- ECharts 容器有非零 canvas。
- `1h / 6h / 24h / 7d` 切换不报错。
- 页面轮询后卡片 DOM 不整体重建。

- [x] **步骤 4：验证错误状态**

暂停网络或注入失败响应，确认旧曲线保留、状态显示异常、页面不崩溃。

- [x] **步骤 5：保存截图**

保存桌面和移动端截图到 `.superpowers/` 下的验证目录，检查没有文字溢出、卡片重叠或图表空白。

- [x] **检查点**

向用户展示截图路径和 Playwright 检查结果；按项目规则不自动 commit。

## 任务 10：文档与全量回归

**文件：**
- 修改：`README.md`
- 修改：`docs/usage-guide.md`
- 修改：`docs/workflow.md`


- [x] **步骤 1：更新 README**

增加：

```markdown
## App Store 实时评分

Web 管理台新增 `/appstore` 页面：

- 独立 App Store 应用清单，每 30 秒采集一次评分。
- 每应用独立折线图，支持 1h / 6h / 24h / 7d。
- 页面每 10 秒轮询确定性 API，不调用 Agent 或 LLM。
- 可将应用同步到 `monitored_products` 注册表。
```

- [x] **步骤 2：更新 workflow**

在 Web 管理台数据流后增加：

```markdown
App Store 实时评分：
  appstore_apps -> 30s AppStoreCollector 任务
    -> appstore_rating_samples(24h)
    -> appstore_rating_rollups(30d, 5m bucket)
    -> /api/appstore/overview -> ECharts 卡片网格
```

- [x] **步骤 3：运行定向测试**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_appstore_live.py tests\test_webapp.py tests\test_collectors.py -q
```

预期：本次新增测试全部 PASS。

- [x] **步骤 4：运行全量本地测试**

运行：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

预期：除仓库既有日期敏感失败外全部 PASS；单独报告既有失败，不混入本次结论。

- [x] **步骤 5：静态检查**

运行：

```powershell
.\.venv\Scripts\python.exe -m compileall -q appstore_live collectors storage tools webapp tests main.py config.py
git diff --check
```

预期：compileall exit 0；diff check 无错误，只允许 LF/CRLF 提示。

- [x] **检查点**

展示 `git status --short`、`git diff --stat`、测试结果和截图路径；等待用户决定是否 commit。按项目规则不自动 commit 或 push。
