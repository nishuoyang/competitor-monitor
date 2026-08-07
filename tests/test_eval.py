"""Eval tools tests: record + aggregation."""

from __future__ import annotations

from tools.eval import eval_summary, record_run


def test_record_and_summary(tmp_db):
    record_run("task A", True, tool_calls=4, latency_ms=1200)
    record_run("task B", False, error="max steps", tool_calls=3, latency_ms=800)
    record_run("task A", True, tool_calls=5, latency_ms=900)

    s = eval_summary(7)
    assert s["total_runs"] == 3
    assert s["success_runs"] == 2
    assert s["success_rate"] == 0.6667
    assert s["avg_latency_ms"] == 1050
    assert s["max_latency_ms"] == 1200


def test_summary_empty(tmp_db):
    s = eval_summary(7)
    assert s["total_runs"] == 0
    assert s["success_rate"] is None
