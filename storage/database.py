"""SQLite persistence for baselines, raw data and alerts.

The database module is deliberately free of any LLM logic. The Agent may
only reach the database through the tool functions in ``tools/``.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime
from typing import Any

import config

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
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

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
        self, product_id: str, metric: str, days: int
    ) -> list[dict[str, Any]]:
        """Rows with metric == value within the last `days` days, oldest first."""
        cutoff = _iso_days_ago(days)
        rows = self.execute(
            "SELECT product_id, metric, value, collected_at FROM raw_data "
            "WHERE product_id = ? AND metric = ? AND collected_at >= ? "
            "ORDER BY collected_at ASC",
            (product_id, metric, cutoff),
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                r["value"] = json.loads(r["value"])
            except json.JSONDecodeError:
                pass  # leave as raw text
            out.append(r)
        return out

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
