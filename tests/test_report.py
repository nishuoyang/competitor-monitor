"""Report tool tests: renders template, writes to disk, handles empty data."""

from __future__ import annotations

import re

from tools.report import generate_report


def test_generate_report_renders_all_sections(tmp_db):
    r = generate_report(
        summary="巡检完成，发现价格异常。",
        checks=[
            {"product_id": "ecommerce:P1", "metric": "price", "current": 55.8,
             "baseline": 90.7, "deviation": "-38.4%", "status": "ANOMALY"}
        ],
        alerts=[{"product_id": "ecommerce:P1", "severity": "warning", "detail": "价格下跌"}],
        findings=[{"title": "P1 异常", "body": "偏离 38%"}],
        scope="P1",
    )
    assert r["chars"] > 0
    assert r["template"] == "report.md.j2"
    text = open(r["report_path"], encoding="utf-8").read()
    assert "竞品巡检报告" in text
    assert "价格异常" in text          # summary
    assert "ANOMALY" in text           # check table
    assert "WARNING" in text           # alert section
    assert "P1 异常" in text           # findings


def test_generate_report_empty(tmp_db):
    r = generate_report(summary="无异常。")
    text = open(r["report_path"], encoding="utf-8").read()
    assert "本次巡检未产生检查项" in text  # empty-state block


def test_report_file_pattern(tmp_db):
    r = generate_report(summary="x")
    assert re.search(r"report-\d{8}-\d{6}\.md$", r["report_path"])


def test_generate_report_html(tmp_db):
    r = generate_report(
        summary="异常",
        checks=[{"product_id": "p", "metric": "m", "status": "ANOMALY"}],
        alerts=[{"product_id": "p", "severity": "warning", "detail": "d"}],
        findings=[{"title": "t", "body": "b"}],
        scope="p",
        format="html",
    )
    assert r["format"] == "html"
    assert r["report_path"].endswith(".html")
    text = open(r["report_path"], encoding="utf-8").read()
    assert "<!DOCTYPE html>" in text
    assert "status-anomaly" in text          # styled status
    assert "badge warning" in text           # severity badge


def test_generate_report_invalid_format(tmp_db):
    import pytest

    with pytest.raises(ValueError, match="Unknown report format"):
        generate_report("x", format="pdf")
