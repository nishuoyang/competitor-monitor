"""基线、原始数据与告警的 SQLite 持久化。

本数据库模块刻意不包含任何 LLM 逻辑。Agent 只能通过
``tools/`` 中的工具函数访问数据库。
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime
from typing import Any

import config

# 编号迁移清单：只加列加表，编号单调递增且已发布的步骤不可回改。
# SCHEMA_VERSION 由末项派生，避免「加了迁移却忘了升版本号」时 /readyz 误判就绪。
_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (1, "_migrate_v1_eval_columns"),
    (2, "_migrate_v2_run_metrics"),
    (3, "_migrate_v3_api_columns"),
)
SCHEMA_VERSION = _MIGRATIONS[-1][0]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_data (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id TEXT NOT NULL,
    metric TEXT NOT NULL,
    value TEXT NOT NULL,              -- JSON-encoded value
    collected_at TEXT NOT NULL        -- ISO-8601 timestamp
);
CREATE INDEX IF NOT EXISTS idx_raw_data_product_metric
    ON raw_data(product_id, metric);
CREATE INDEX IF NOT EXISTS idx_raw_data_collected_at
    ON raw_data(collected_at);

CREATE TABLE IF NOT EXISTS baselines (
    product_id TEXT NOT NULL,
    metric TEXT NOT NULL,
    value TEXT NOT NULL,              -- JSON-encoded value
    window_days INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (product_id, metric, window_days)
);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id TEXT NOT NULL,
    alert_type TEXT NOT NULL,
    severity TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alerts_product_time
    ON alerts(product_id, created_at);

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
    error_summary TEXT,                -- first collection/execution error text
    run_id TEXT,                       -- P1-3: stable per-run identity
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_eval_runs_created
    ON eval_runs(created_at);

CREATE TABLE IF NOT EXISTS notification_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_id INTEGER,                  -- FK to alerts.id (nullable for console-only)
    product_id TEXT NOT NULL,
    channel TEXT NOT NULL,             -- feishu | dingtalk | console
    success INTEGER NOT NULL,          -- 1 = sent, 0 = failed
    error TEXT,                        -- error message when failed
    message TEXT,                      -- truncated message sent
    sent_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_notification_logs_alert
    ON notification_logs(alert_id);
CREATE INDEX IF NOT EXISTS idx_notification_logs_sent
    ON notification_logs(sent_at);

CREATE TABLE IF NOT EXISTS monitored_products (
    product_id TEXT PRIMARY KEY,       -- e.g. "github:facebook/react"
    source TEXT NOT NULL,              -- collector source: github | ecommerce_demo | appstore | ...
    args TEXT NOT NULL,                -- JSON args for the collector (e.g. {"owner": "facebook", "repo": "react"})
    metric TEXT NOT NULL,              -- metric to monitor, e.g. latest_version / price / rating
    active INTEGER NOT NULL DEFAULT 1, -- 1 = monitored by scheduler, 0 = paused
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduler_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    interval_minutes INTEGER NOT NULL DEFAULT 0,
    start_now INTEGER NOT NULL DEFAULT 0,
    start_at TEXT NOT NULL DEFAULT '09:00',
    updated_at TEXT NOT NULL
);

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

CREATE TABLE IF NOT EXISTS alert_explanations (
    alert_id INTEGER PRIMARY KEY,
    facts TEXT NOT NULL,        -- JSON array of {text, evidence_index}
    inference TEXT NOT NULL,
    sources TEXT NOT NULL,      -- JSON array of {title, url}
    search_query TEXT,
    search_used INTEGER NOT NULL DEFAULT 0,
    model TEXT,
    created_at TEXT NOT NULL
);

-- P1-1: reports are first-class rows, not just files on disk.
-- `id` is a stable generated token so two checks in the same second never
-- overwrite each other. `path` is UNIQUE so backfilling is idempotent.
CREATE TABLE IF NOT EXISTS reports (
    id TEXT PRIMARY KEY,
    format TEXT NOT NULL,             -- md | html
    path TEXT NOT NULL UNIQUE,
    scope TEXT,
    summary TEXT,
    product_id TEXT,
    generated_at TEXT NOT NULL,
    checks_json TEXT NOT NULL DEFAULT '[]',
    alerts_json TEXT NOT NULL DEFAULT '[]',
    findings_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reports_created ON reports(created_at);

-- P1-2: pending HITL runs survive a Web process restart.
CREATE TABLE IF NOT EXISTS hitl_pending (
    token TEXT PRIMARY KEY,
    task TEXT NOT NULL,
    thread_id TEXT NOT NULL,          -- LangGraph checkpoint key for resume()
    product_id TEXT,
    alerts_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    deadline TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',  -- pending|approved|rejected|expired
    resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_hitl_pending_status ON hitl_pending(status);

-- P1-2: every approval/rejection is audited (actor + time + reason).
CREATE TABLE IF NOT EXISTS alert_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token TEXT NOT NULL,
    alert_id INTEGER,
    product_id TEXT,
    severity TEXT,
    decision TEXT NOT NULL,           -- approve | reject
    decided_by TEXT NOT NULL,         -- web | cli | timeout
    reason TEXT,
    decided_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alert_decisions_token ON alert_decisions(token);

-- P1-3 / P2-1: run lifecycle + real cost metrics.
CREATE TABLE IF NOT EXISTS schema_version (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    version INTEGER NOT NULL,
    applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_runs (
    run_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    task TEXT NOT NULL,
    product_id TEXT,
    status TEXT NOT NULL,             -- created|running|paused|approved|rejected|done|failed|cancelled
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    tool_calls INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    max_steps_exhausted INTEGER NOT NULL DEFAULT 0,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_agent_runs_created ON agent_runs(created_at);

-- P1-5: rejected observations are traced instead of silently dropped.
CREATE TABLE IF NOT EXISTS data_quality (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id TEXT,
    metric TEXT,
    value TEXT,
    status TEXT NOT NULL,             -- rejected|suspect
    reason TEXT NOT NULL,
    observed_at TEXT NOT NULL
);

-- P2-3: scheduler execution / misfire / catch-up bookkeeping.
CREATE TABLE IF NOT EXISTS scheduler_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    product_id TEXT,
    status TEXT NOT NULL,             -- started|finished|failed|misfired|catch_up
    detail TEXT,
    recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scheduler_runs_job ON scheduler_runs(job_id);

-- P2-2: composite index for the batched alert query.
CREATE INDEX IF NOT EXISTS idx_alerts_created_severity
    ON alerts(created_at, severity);
CREATE INDEX IF NOT EXISTS idx_notification_logs_alert_id
    ON notification_logs(alert_id);
"""


class Database:
    """Thin wrapper over a single sqlite3 connection with a write lock.

    Not safe for multiple processes, but thread-safe for the agent loop.
    """

    def __init__(self, db_path: str) -> None:
        parent = os.path.dirname(db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        # P2-2: WAL + bounded busy wait so a checkpoint write from a worker
        # thread cannot fail with "database is locked".
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(_SCHEMA)
        self._migrate()
        self._conn.commit()

    # --- versioned migrations (P2-2) -------------------------------------

    def _migrate(self) -> None:
        """Apply numbered, additive migrations to pre-existing databases.

        ``CREATE TABLE IF NOT EXISTS`` never adds columns, so each schema
        change that touches an existing table lives in a numbered step.
        The applied version is stored in ``schema_version`` so re-opening an
        old database is lossless and repeatable.
        """
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_version ("
            "id INTEGER PRIMARY KEY CHECK (id = 1), "
            "version INTEGER NOT NULL, applied_at TEXT NOT NULL)"
        )
        row = self._conn.execute(
            "SELECT version FROM schema_version WHERE id = 1"
        ).fetchone()
        current = int(row["version"]) if row else 0
        for version, method_name in _MIGRATIONS:
            if version <= current:
                continue
            getattr(self, method_name)()
            self._conn.execute(
                "INSERT INTO schema_version (id, version, applied_at) VALUES (1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET version = excluded.version, "
                "applied_at = excluded.applied_at",
                (version, datetime.now().isoformat(timespec="seconds")),
            )
            current = version

    @staticmethod
    def _add_columns(table: str, columns: tuple[tuple[str, str], ...], conn) -> None:
        existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    def _migrate_v1_eval_columns(self) -> None:
        self._add_columns(
            "eval_runs",
            (("product_id", "TEXT"), ("collection_ok", "INTEGER"),
             ("error_summary", "TEXT")),
            self._conn,
        )

    def _migrate_v2_run_metrics(self) -> None:
        self._add_columns(
            "eval_runs",
            (("run_id", "TEXT"),
             ("prompt_tokens", "INTEGER NOT NULL DEFAULT 0"),
             ("completion_tokens", "INTEGER NOT NULL DEFAULT 0")),
            self._conn,
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_eval_runs_run_id ON eval_runs(run_id)"
        )

    def _migrate_v3_api_columns(self) -> None:
        """v3：服务 API 的加列加表（docs/api-spec.md 第 8 节）。

        只加不删：旧代码读新库时多出的列会被忽略，因此代码回滚不必回滚数据库。
        ``status`` 新增取值 ``cancelled`` 是 TEXT 列，无需 DDL，只由
        ``service/jobstore.py`` 的状态映射与本文件注释同步语义。
        """
        self._add_columns(
            "agent_runs",
            (
                ("source", "TEXT NOT NULL DEFAULT 'cli'"),
                ("cancel_requested_at", "TEXT"),
                ("idempotency_key", "TEXT"),
            ),
            self._conn,
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS api_idempotency ("
            "key TEXT PRIMARY KEY, "
            "run_id TEXT NOT NULL, "
            "request_hash TEXT NOT NULL, "
            "created_at TEXT NOT NULL)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_api_idempotency_created "
            "ON api_idempotency(created_at)"
        )

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        """Run a query; returns rows as dicts."""
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            self._conn.commit()
        return [dict(r) for r in rows]

    # --- raw_data ---

    def insert_raw(
        self, product_id: str, metric: str, value: Any, collected_at: str
    ) -> None:
        self.execute(
            "INSERT INTO raw_data (product_id, metric, value, collected_at) VALUES (?, ?, ?, ?)",
            (product_id, metric, json.dumps(value, ensure_ascii=False), collected_at),
        )

    def query_raw(
        self, product_id: str, metric: str, days: int,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Rows within `days`, oldest first.

        P2-2: an optional ``limit`` keeps the most recent N points so a
        high-frequency series cannot be dumped wholesale into an LLM context.
        """
        cutoff = _iso_days_ago(days)
        if limit is None:
            rows = self.execute(
                "SELECT product_id, metric, value, collected_at FROM raw_data "
                "WHERE product_id = ? AND metric = ? AND collected_at >= ? "
                "ORDER BY collected_at ASC",
                (product_id, metric, cutoff),
            )
        else:
            rows = self.execute(
                "SELECT product_id, metric, value, collected_at FROM ("
                "  SELECT product_id, metric, value, collected_at FROM raw_data "
                "  WHERE product_id = ? AND metric = ? AND collected_at >= ? "
                "  ORDER BY collected_at DESC LIMIT ?"
                ") ORDER BY collected_at ASC",
                (product_id, metric, cutoff, min(max(limit, 1), 10000)),
            )
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                r["value"] = json.loads(r["value"])
            except json.JSONDecodeError:
                pass  # leave as raw text
            out.append(r)
        return out

    def cleanup_raw_data(self, days: int = 90) -> int:
        """P2-2: TTL for high-frequency observations; returns deleted rows."""
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM raw_data WHERE collected_at < ?",
                (_iso_days_ago(days),),
            )
            self._conn.commit()
        return int(cur.rowcount)

    def update_baseline(
        self, product_id: str, metric: str, value: Any, window_days: int
    ) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        self.execute(
            "INSERT INTO baselines (product_id, metric, value, window_days, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (product_id, metric, window_days) "
            "DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (product_id, metric, json.dumps(value, ensure_ascii=False), window_days, now),
        )

    def get_baseline(
        self, product_id: str, metric: str, window_days: int
    ) -> dict[str, Any] | None:
        rows = self.execute(
            "SELECT product_id, metric, value, window_days, updated_at FROM baselines "
            "WHERE product_id = ? AND metric = ? AND window_days = ?",
            (product_id, metric, window_days),
        )
        if not rows:
            return None
        r = rows[0]
        try:
            r["value"] = json.loads(r["value"])
        except json.JSONDecodeError:
            pass
        return r

    # --- alerts ---

    def insert_alert(
        self, product_id: str, alert_type: str, severity: str, detail: str
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO alerts (product_id, alert_type, severity, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    product_id,
                    alert_type,
                    severity,
                    detail,
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )
            self._conn.commit()
        return int(cur.lastrowid)

    def create_alert_atomic(
        self,
        product_id: str,
        alert_type: str,
        severity: str,
        detail: str,
        window_hours: int,
    ) -> dict[str, Any]:
        """Dedup + escalation in ONE transaction (P1-5).

        The old path did SELECT and INSERT under two separate lock
        acquisitions, so concurrent checks could both observe "no duplicate"
        and insert two rows. Here the whole decision happens under one lock
        with a single commit. ``should_notify`` makes an escalation fire
        exactly once instead of on every repeat.
        """
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            dup = self._conn.execute(
                "SELECT * FROM alerts WHERE product_id = ? AND alert_type = ? "
                "AND created_at >= ? ORDER BY created_at DESC LIMIT 1",
                (product_id, alert_type, _iso_hours_ago(window_hours)),
            ).fetchone()
            if dup is None:
                cur = self._conn.execute(
                    "INSERT INTO alerts "
                    "(product_id, alert_type, severity, detail, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (product_id, alert_type, severity, detail, now),
                )
                self._conn.commit()
                return {
                    "alert_id": int(cur.lastrowid),
                    "created": True,
                    "suppressed": False,
                    "escalated": False,
                    "should_notify": True,
                    "current_severity": severity,
                    "reason": "Alert recorded",
                }

            row = dict(dup)
            old_severity = row["severity"]
            old_detail = row["detail"] or ""
            if old_severity == "warning" and severity in ("warning", "critical"):
                escalated = True
                current_severity = "critical"
                if "[升级:" in old_detail:
                    should_notify = False  # already notified the escalation
                else:
                    self._conn.execute(
                        "UPDATE alerts SET severity = 'critical', "
                        "detail = detail || ' [升级: 同类告警重复出现]' WHERE id = ?",
                        (row["id"],),
                    )
                    should_notify = True
            elif old_severity == "critical":
                escalated = True
                current_severity = "critical"
                should_notify = False
                self._conn.execute(
                    "UPDATE alerts SET detail = detail || ' [重复确认]' WHERE id = ?",
                    (row["id"],),
                )
            else:
                escalated = False
                current_severity = old_severity
                should_notify = False
            self._conn.commit()
            return {
                "alert_id": row["id"],
                "created": False,
                "suppressed": True,
                "existing_alert_id": row["id"],
                "escalated": escalated,
                "should_notify": should_notify,
                "current_severity": current_severity,
                "reason": (
                    f"Duplicate alert suppressed: same product+type within "
                    f"last {window_hours}h"
                    + ("; severity escalated to critical" if escalated else "")
                ),
            }

    def find_recent_alert(
        self, product_id: str, alert_type: str, hours: int
    ) -> dict[str, Any] | None:
        rows = self.execute(
            "SELECT * FROM alerts "
            "WHERE product_id = ? AND alert_type = ? AND created_at >= ? "
            "ORDER BY created_at DESC LIMIT 1",
            (product_id, alert_type, _iso_hours_ago(hours)),
        )
        return rows[0] if rows else None

    def query_alerts(
        self,
        days: int = 7,
        severity: str | None = None,
        product_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Alerts within the window (optional filters), newest first.

        P2-2: notification logs are fetched in ONE batched ``IN`` query
        instead of one query per alert (N+1 -> constant).
        """
        sql = "SELECT * FROM alerts WHERE created_at >= ?"
        params: list[Any] = [_iso_days_ago(days)]
        if severity:
            sql += " AND severity = ?"
            params.append(severity)
        if product_id:
            sql += " AND product_id = ?"
            params.append(product_id)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(min(max(limit, 1), 1000))
        rows = self.execute(sql, tuple(params))
        by_alert: dict[int, list[dict[str, Any]]] = {}
        if rows:
            ids = [r["id"] for r in rows]
            marks = ",".join("?" for _ in ids)
            notes = self.execute(
                "SELECT alert_id, channel, success, error, sent_at "
                f"FROM notification_logs WHERE alert_id IN ({marks}) "
                "ORDER BY sent_at DESC",
                tuple(ids),
            )
            for note in notes:
                by_alert.setdefault(note["alert_id"], []).append(note)
        for r in rows:
            r["notifications"] = by_alert.get(r["id"], [])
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

    # --- eval_runs ---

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
        run_id: str | None = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> None:
        """Record one agent run for success-rate evaluation (P2-1 cost metrics)."""
        self.execute(
            "INSERT INTO eval_runs "
            "(task, success, error, tool_calls, latency_ms, created_at, "
            "product_id, collection_ok, error_summary, "
            "run_id, prompt_tokens, completion_tokens) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                run_id,
                prompt_tokens,
                completion_tokens,
            ),
        )

    def eval_summary(self, days: int = 7) -> dict[str, Any]:
        """Aggregate success rate over the last `days` days."""
        cutoff = _iso_days_ago(days)
        rows = self.execute(
            "SELECT success, COUNT(*) AS n, "
            "AVG(latency_ms) AS avg_ms, MAX(latency_ms) AS max_ms "
            "FROM eval_runs WHERE created_at >= ? GROUP BY success",
            (cutoff,),
        )
        by_success = {r["success"]: r for r in rows}
        total = sum(r["n"] for r in rows)
        success_n = by_success.get(1, {}).get("n", 0)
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

    # --- alert explanations ---

    def upsert_alert_explanation(
        self,
        alert_id: int,
        facts: list[dict[str, Any]],
        inference: str,
        sources: list[dict[str, Any]],
        search_query: str | None = None,
        search_used: bool = False,
        model: str | None = None,
    ) -> None:
        """Insert or replace the explanation attached to one alert."""
        now = datetime.now().isoformat(timespec="seconds")
        self.execute(
            "INSERT INTO alert_explanations "
            "(alert_id, facts, inference, sources, search_query, search_used, model, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (alert_id) DO UPDATE SET "
            "facts = excluded.facts, inference = excluded.inference, "
            "sources = excluded.sources, search_query = excluded.search_query, "
            "search_used = excluded.search_used, model = excluded.model, "
            "created_at = excluded.created_at",
            (
                alert_id,
                json.dumps(facts, ensure_ascii=False),
                inference,
                json.dumps(sources, ensure_ascii=False),
                search_query,
                1 if search_used else 0,
                model,
                now,
            ),
        )

    def get_alert_explanation(self, alert_id: int) -> dict[str, Any] | None:
        """Return the explanation for one alert, or None when absent."""
        rows = self.execute(
            "SELECT * FROM alert_explanations WHERE alert_id = ?", (alert_id,)
        )
        if not rows:
            return None
        row = rows[0]
        row["facts"] = json.loads(row["facts"] or "[]")
        row["sources"] = json.loads(row["sources"] or "[]")
        row["search_used"] = bool(row["search_used"])
        return row

    # --- notification_logs ---

    def insert_notification_log(
        self,
        alert_id: int | None,
        product_id: str,
        channel: str,
        success: bool,
        error: str | None = None,
        message: str | None = None,
    ) -> None:
        """Record one notification send attempt for audit."""
        self.execute(
            "INSERT INTO notification_logs "
            "(alert_id, product_id, channel, success, error, message, sent_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                alert_id,
                product_id,
                channel,
                1 if success else 0,
                error,
                message[: config.NOTIFICATION_MESSAGE_MAX] if message else None,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )

    def notification_summary(self, days: int = 7) -> dict[str, Any]:
        """Aggregate notification success rate over the last `days` days."""
        cutoff = _iso_days_ago(days)
        rows = self.execute(
            "SELECT channel, success, COUNT(*) AS n "
            "FROM notification_logs WHERE sent_at >= ? "
            "GROUP BY channel, success",
            (cutoff,),
        )
        total = sum(r["n"] for r in rows)
        sent = sum(r["n"] for r in rows if r["success"] == 1)
        return {
            "window_days": days,
            "total_attempts": total,
            "successful": sent,
            "failed": total - sent,
            "success_rate": round(sent / total, 4) if total else None,
            "by_channel": {
                r["channel"]: {
                    "sent": r["n"] if r["success"] == 1 else 0,
                    "failed": r["n"] if r["success"] == 0 else 0,
                }
                for r in rows
            },
        }

    # --- monitored_products ---

    def upsert_product(
        self, product_id: str, source: str, args: dict[str, Any], metric: str
    ) -> None:
        """Register (or update) a monitored product."""
        self.execute(
            "INSERT INTO monitored_products (product_id, source, args, metric, created_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (product_id) DO UPDATE SET "
            "source = excluded.source, args = excluded.args, metric = excluded.metric, "
            "active = 1",
            (
                product_id,
                source,
                json.dumps(args, ensure_ascii=False),
                metric,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )

    def list_products(self, active_only: bool = True) -> list[dict[str, Any]]:
        """All monitored products (optionally active only)."""
        where = "WHERE active = 1" if active_only else ""
        rows = self.execute(
            f"SELECT product_id, source, args, metric, active, created_at "
            f"FROM monitored_products {where} ORDER BY product_id"
        )
        for r in rows:
            try:
                r["args"] = json.loads(r["args"])
            except json.JSONDecodeError:
                pass
        return rows

    def deactivate_product(self, product_id: str) -> None:
        """Pause monitoring for a product."""
        self.execute(
            "UPDATE monitored_products SET active = 0 WHERE product_id = ?",
            (product_id,),
        )

    # --- scheduler settings ---

    def get_scheduler_settings(self) -> dict[str, Any] | None:
        """Return the single Web scheduler settings row, if one was saved."""
        rows = self.execute(
            "SELECT interval_minutes, start_now, start_at, updated_at "
            "FROM scheduler_settings WHERE id = 1"
        )
        if not rows:
            return None
        r = rows[0]
        return {
            "interval_minutes": int(r["interval_minutes"]),
            "start_now": bool(r["start_now"]),
            "start_at": r["start_at"],
            "updated_at": r["updated_at"],
        }

    def upsert_scheduler_settings(
        self,
        interval_minutes: int,
        start_now: bool,
        start_at: str,
    ) -> None:
        """Persist the scheduler settings used by the Web console."""
        self.execute(
            "INSERT INTO scheduler_settings "
            "(id, interval_minutes, start_now, start_at, updated_at) "
            "VALUES (1, ?, ?, ?, ?) "
            "ON CONFLICT (id) DO UPDATE SET "
            "interval_minutes = excluded.interval_minutes, "
            "start_now = excluded.start_now, "
            "start_at = excluded.start_at, "
            "updated_at = excluded.updated_at",
            (
                interval_minutes,
                1 if start_now else 0,
                start_at,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )

    # --- appstore_live ---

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

    # --- reports (P1-1) -------------------------------------------------

    @staticmethod
    def _public_report(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "format": row["format"],
            "path": row["path"],
            "scope": row["scope"],
            "summary": row["summary"],
            "product_id": row["product_id"],
            "generated_at": row["generated_at"],
            "created_at": row["created_at"],
            "check_count": len(json.loads(row["checks_json"] or "[]")),
            "alert_count": len(json.loads(row["alerts_json"] or "[]")),
        }

    @classmethod
    def _hydrate_report(cls, row: dict[str, Any]) -> dict[str, Any]:
        out = cls._public_report(row)
        out["checks"] = json.loads(row["checks_json"] or "[]")
        out["alerts"] = json.loads(row["alerts_json"] or "[]")
        out["findings"] = json.loads(row["findings_json"] or "[]")
        return out

    def insert_report(
        self,
        *,
        report_id: str,
        format: str,
        path: str,
        scope: str | None,
        summary: str,
        product_id: str | None,
        generated_at: str,
        checks: list[dict[str, Any]] | None = None,
        alerts: list[dict[str, Any]] | None = None,
        findings: list[dict[str, Any]] | None = None,
        created_at: str | None = None,
    ) -> str:
        """Idempotent by UNIQUE(path): backfilling the same file is a no-op."""
        self.execute(
            "INSERT OR IGNORE INTO reports "
            "(id, format, path, scope, summary, product_id, generated_at, "
            " checks_json, alerts_json, findings_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                report_id, format, path, scope, summary, product_id, generated_at,
                json.dumps(checks or [], ensure_ascii=False, default=str),
                json.dumps(alerts or [], ensure_ascii=False, default=str),
                json.dumps(findings or [], ensure_ascii=False, default=str),
                created_at or datetime.now().isoformat(timespec="microseconds"),
            ),
        )
        return report_id

    def report_path_exists(self, path: str) -> bool:
        return bool(self.execute("SELECT 1 FROM reports WHERE path = ?", (path,)))

    def count_reports(self) -> int:
        return self.execute("SELECT COUNT(*) AS n FROM reports")[0]["n"]

    def list_reports(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.execute(
            "SELECT * FROM reports ORDER BY created_at DESC, id DESC LIMIT ?",
            (min(max(limit, 1), 200),),
        )
        return [self._public_report(r) for r in rows]

    def get_report(self, report_id: str) -> dict[str, Any] | None:
        rows = self.execute("SELECT * FROM reports WHERE id = ?", (report_id,))
        return self._hydrate_report(rows[0]) if rows else None

    def get_previous_report(self, report_id: str) -> dict[str, Any] | None:
        rows = self.execute(
            "SELECT created_at FROM reports WHERE id = ?", (report_id,)
        )
        if not rows:
            return None
        prev = self.execute(
            "SELECT * FROM reports WHERE created_at <= ? AND id != ? "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (rows[0]["created_at"], report_id),
        )
        return self._hydrate_report(prev[0]) if prev else None

    # --- HITL pending + decisions (P1-2) --------------------------------

    def insert_pending_run(
        self,
        *,
        token: str,
        task: str,
        thread_id: str,
        product_id: str | None,
        alerts: list[dict[str, Any]],
        created_at: str,
        deadline: str,
    ) -> None:
        self.execute(
            "INSERT OR REPLACE INTO hitl_pending "
            "(token, task, thread_id, product_id, alerts_json, created_at, "
            " deadline, status) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')",
            (
                token, task, thread_id, product_id,
                json.dumps(alerts, ensure_ascii=False, default=str),
                created_at, deadline,
            ),
        )

    def list_pending_runs(self) -> list[dict[str, Any]]:
        rows = self.execute(
            "SELECT * FROM hitl_pending WHERE status = 'pending' ORDER BY created_at"
        )
        return [{**r, "alerts": json.loads(r["alerts_json"] or "[]")} for r in rows]

    def resolve_pending_run(self, token: str, status: str) -> None:
        self.execute(
            "UPDATE hitl_pending SET status = ?, resolved_at = ? WHERE token = ?",
            (status, datetime.now().isoformat(timespec="seconds"), token),
        )

    def insert_alert_decision(
        self,
        *,
        token: str,
        alert_id: Any,
        product_id: str | None,
        severity: str | None,
        decision: str,
        decided_by: str,
        reason: str | None = None,
    ) -> None:
        self.execute(
            "INSERT INTO alert_decisions "
            "(token, alert_id, product_id, severity, decision, decided_by, "
            " reason, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                token, alert_id, product_id, severity, decision, decided_by,
                reason, datetime.now().isoformat(timespec="seconds"),
            ),
        )

    def list_alert_decisions(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.execute(
            "SELECT * FROM alert_decisions ORDER BY id DESC LIMIT ?",
            (min(max(limit, 1), 200),),
        )

    # --- agent run lifecycle (P1-3 / P2-1) -------------------------------

    def start_agent_run(
        self, *, run_id: str, thread_id: str, task: str,
        product_id: str | None = None, source: str = "cli",
    ) -> None:
        """Mark a run as started.

        服务 API 会先用 status='created' 预创建行（排队态对调用方可见），worker
        启动时再走到这里：ON CONFLICT 把它翻成 running，同时保留预创建时的
        created_at / source / idempotency_key。CLI 与 Web 路径没有预创建行，
        仍是一次插入即 running。
        """
        now = datetime.now().isoformat(timespec="seconds")
        self.execute(
            "INSERT INTO agent_runs "
            "(run_id, thread_id, task, product_id, status, created_at, updated_at, source) "
            "VALUES (?, ?, ?, ?, 'running', ?, ?, ?) "
            "ON CONFLICT(run_id) DO UPDATE SET "
            "status = 'running', updated_at = excluded.updated_at",
            (run_id, thread_id, task[:500], product_id, now, now, source),
        )

    def update_agent_run(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        allowed = {
            "status", "tool_calls", "prompt_tokens", "completion_tokens",
            "latency_ms", "max_steps_exhausted", "error",
        }
        columns = [k for k in fields if k in allowed]
        if not columns:
            return
        assignments = ", ".join(f"{k} = ?" for k in columns)
        params = [int(fields[k]) if k in {
            "tool_calls", "prompt_tokens", "completion_tokens",
            "latency_ms", "max_steps_exhausted",
        } else fields[k] for k in columns]
        params.extend([
            datetime.now().isoformat(timespec="seconds"), run_id,
        ])
        self.execute(
            f"UPDATE agent_runs SET {assignments}, updated_at = ? WHERE run_id = ?",
            tuple(params),
        )

    def get_agent_run(self, run_id: str) -> dict[str, Any] | None:
        rows = self.execute("SELECT * FROM agent_runs WHERE run_id = ?", (run_id,))
        return rows[0] if rows else None

    def list_agent_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.execute(
            "SELECT * FROM agent_runs ORDER BY created_at DESC, run_id DESC LIMIT ?",
            (min(max(limit, 1), 200),),
        )

    # --- data quality trace (P1-5) ---------------------------------------

    def insert_data_quality(
        self, *, product_id: str | None, metric: str | None,
        value: Any, status: str, reason: str,
    ) -> None:
        self.execute(
            "INSERT INTO data_quality "
            "(product_id, metric, value, status, reason, observed_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                product_id, metric, json.dumps(value, ensure_ascii=False, default=str),
                status, reason, datetime.now().isoformat(timespec="seconds"),
            ),
        )

    # --- scheduler execution log (P2-3) ----------------------------------

    def insert_scheduler_run(
        self, *, job_id: str, product_id: str | None,
        status: str, detail: str | None = None,
    ) -> None:
        self.execute(
            "INSERT INTO scheduler_runs "
            "(job_id, product_id, status, detail, recorded_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (job_id, product_id, status, detail,
             datetime.now().isoformat(timespec="seconds")),
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _iso_days_ago(days: int) -> str:
    """ISO-8601 timestamp `days` days ago, lexicographically comparable."""
    from datetime import timedelta

    return (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")


def _iso_hours_ago(hours: int) -> str:
    from datetime import timedelta

    return (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
