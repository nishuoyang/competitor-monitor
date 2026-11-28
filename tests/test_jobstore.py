"""service/jobstore.py：迁移 v3、幂等键、状态映射与就绪检查。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

import pytest

import config
from service import jobstore
from service.jobstore import IdempotencyRecord, RunStatus
from storage.database import Database, SCHEMA_VERSION

_LEGACY_AGENT_RUNS = """
CREATE TABLE agent_runs (
    run_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    task TEXT NOT NULL,
    product_id TEXT,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    tool_calls INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    max_steps_exhausted INTEGER NOT NULL DEFAULT 0,
    error TEXT
);
"""


# --- 迁移 v3 ---------------------------------------------------------------

def test_schema_version_matches_last_migration(tmp_db):
    row = tmp_db.execute("SELECT version FROM schema_version WHERE id = 1")[0]
    assert SCHEMA_VERSION == 3
    assert row["version"] == SCHEMA_VERSION


def test_v3_adds_agent_run_columns(tmp_db):
    columns = {r["name"] for r in tmp_db.execute("PRAGMA table_info(agent_runs)")}
    assert {"source", "cancel_requested_at", "idempotency_key"} <= columns


def test_v3_creates_idempotency_table_and_index(tmp_db):
    tables = {
        r["name"]
        for r in tmp_db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    indexes = {
        r["name"]
        for r in tmp_db.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
    }
    assert "api_idempotency" in tables
    assert "idx_api_idempotency_created" in indexes


def test_v3_upgrades_legacy_database_without_data_loss(tmp_path):
    """v2 旧库升级：加列不重建表，历史行保留且新列取默认值。"""
    path = str(tmp_path / "legacy.db")
    conn = sqlite3.connect(path)
    conn.executescript(_LEGACY_AGENT_RUNS)
    conn.execute(
        "CREATE TABLE schema_version ("
        "id INTEGER PRIMARY KEY CHECK (id = 1), "
        "version INTEGER NOT NULL, applied_at TEXT NOT NULL)"
    )
    conn.execute("INSERT INTO schema_version VALUES (1, 2, '2026-01-01T00:00:00')")
    conn.execute(
        "INSERT INTO agent_runs "
        "(run_id, thread_id, task, status, created_at, updated_at) "
        "VALUES ('run-old', 'thread-old', 'legacy task', 'done', "
        "'2026-01-01T00:00:00', '2026-01-01T00:00:00')"
    )
    conn.commit()
    conn.close()

    db = Database(path)
    try:
        version = db.execute("SELECT version FROM schema_version WHERE id = 1")[0]
        assert version["version"] == SCHEMA_VERSION
        row = db.get_agent_run("run-old")
        assert row is not None
        assert row["task"] == "legacy task"
        assert row["source"] == "cli"          # 新列回填默认值
        assert row["cancel_requested_at"] is None
        assert row["idempotency_key"] is None
    finally:
        db.close()

    reopened = Database(path)                  # 重复打开不应重复 ALTER
    try:
        version = reopened.execute("SELECT version FROM schema_version WHERE id = 1")[0]
        assert version["version"] == SCHEMA_VERSION
        assert reopened.get_agent_run("run-old")["status"] == "done"
    finally:
        reopened.close()


# --- 幂等键 ---------------------------------------------------------------

def test_record_idempotency_creates_then_reuses(tmp_db):
    record, created = jobstore.record_idempotency("key-1", "run-1", "hash-a")
    assert created is True
    assert record == IdempotencyRecord(
        key="key-1", run_id="run-1", request_hash="hash-a",
        created_at=record.created_at,
    )

    again, created_again = jobstore.record_idempotency("key-1", "run-2", "hash-a")
    assert created_again is False
    assert again.run_id == "run-1"
    assert jobstore.get_idempotency("key-1") == again


def test_same_key_different_payload_keeps_first_run(tmp_db):
    jobstore.record_idempotency("key-1", "run-1", "hash-a")
    record, created = jobstore.record_idempotency("key-1", "run-2", "hash-b")
    assert created is False
    assert (record.run_id, record.request_hash) == ("run-1", "hash-a")


def test_unknown_key_returns_none(tmp_db):
    assert jobstore.get_idempotency("nope") is None


def test_expired_key_is_reclaimable(tmp_db):
    jobstore.record_idempotency("key-1", "run-1", "hash-a")
    stale = (datetime.now() - timedelta(hours=config.RUN_TTL_HOURS + 1)).isoformat(
        timespec="seconds"
    )
    tmp_db.execute(
        "UPDATE api_idempotency SET created_at = ? WHERE key = ?", (stale, "key-1")
    )

    assert jobstore.get_idempotency("key-1") is None
    record, created = jobstore.record_idempotency("key-1", "run-2", "hash-b")
    assert created is True
    assert record.run_id == "run-2"


def test_purge_removes_only_expired(tmp_db):
    jobstore.record_idempotency("fresh", "run-1", "hash-a")
    jobstore.record_idempotency("stale", "run-2", "hash-b")
    stale = (datetime.now() - timedelta(hours=config.RUN_TTL_HOURS + 1)).isoformat(
        timespec="seconds"
    )
    tmp_db.execute(
        "UPDATE api_idempotency SET created_at = ? WHERE key = 'stale'", (stale,)
    )

    assert jobstore.purge_expired_idempotency() == 1
    assert jobstore.get_idempotency("fresh") is not None
    assert jobstore.get_idempotency("stale") is None


def test_fingerprint_is_order_independent_and_payload_sensitive():
    left = jobstore.request_fingerprint({"a": 1, "b": [2, 3]})
    right = jobstore.request_fingerprint({"b": [2, 3], "a": 1})
    other = jobstore.request_fingerprint({"a": 2, "b": [2, 3]})
    assert left == right
    assert left != other


# --- 状态映射（api-spec 4.2 硬约束） ---------------------------------------

@pytest.mark.parametrize(
    ("internal", "public"),
    [
        ("created", "queued"),
        ("running", "running"),
        ("paused", "waiting_hitl"),
        ("approved", "succeeded"),
        ("rejected", "succeeded"),
        ("done", "succeeded"),
        ("failed", "failed"),
        ("cancelled", "cancelled"),
    ],
)
def test_internal_status_maps_to_public(internal, public):
    assert jobstore.to_public_status(internal) is RunStatus(public)


def test_rejected_counts_as_success_not_failure():
    """拒绝的是「发通知」，不是巡检本身——归到 failed 会污染失败率统计。"""
    assert jobstore.to_public_status("rejected") is RunStatus.SUCCEEDED


def test_unknown_internal_status_is_rejected_loudly():
    with pytest.raises(ValueError):
        jobstore.to_public_status("exploded")


def test_terminal_and_cancellable_sets():
    assert jobstore.is_cancellable(RunStatus.QUEUED)
    assert jobstore.is_cancellable(RunStatus.RUNNING)
    assert jobstore.is_cancellable(RunStatus.WAITING_HITL)
    assert not jobstore.is_cancellable(RunStatus.SUCCEEDED)
    assert not jobstore.is_cancellable(RunStatus.CANCELLED)

    assert jobstore.is_terminal(RunStatus.SUCCEEDED)
    assert jobstore.is_terminal(RunStatus.FAILED)
    assert jobstore.is_terminal(RunStatus.CANCELLED)
    assert not jobstore.is_terminal(RunStatus.WAITING_HITL)


# --- 就绪检查 -------------------------------------------------------------

def test_readiness_ok(tmp_db):
    state = jobstore.readiness()
    assert state.ready is True
    assert state.schema_version == SCHEMA_VERSION
    assert state.reason is None


def test_readiness_flags_outdated_schema(tmp_db):
    tmp_db.execute("UPDATE schema_version SET version = 2 WHERE id = 1")
    state = jobstore.readiness()
    assert state.ready is False
    assert state.schema_version == 2
    assert "落后" in (state.reason or "")


def test_readiness_survives_unreachable_db(monkeypatch, tmp_path):
    """DB_PATH 指向目录时 sqlite 无法打开——探针必须返回 not ready 而非抛错。"""
    from tools import helpers

    helpers.close_db()
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path))
    try:
        state = jobstore.readiness()
        assert state.ready is False
        assert state.schema_version is None
        assert state.reason == "数据库不可达"
    finally:
        helpers.close_db()
