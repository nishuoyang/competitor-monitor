"""报告工具测试：模板渲染、写入磁盘、空数据处理、稳定 ID、DB 索引。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tools import report as report_tools
from tools.report import generate_report


@pytest.fixture(autouse=True)
def isolated_report_dir(monkeypatch, tmp_path):
    """避免测试把报告产物写进工作区 data/reports/（零残留）。"""
    monkeypatch.setattr(report_tools, "_REPORT_DIR", tmp_path / "reports")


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
    text = Path(r["report_path"]).read_text(encoding="utf-8")
    assert "竞品巡检报告" in text
    assert "价格异常" in text          # summary
    assert "ANOMALY" in text           # check table
    assert "WARNING" in text           # alert section
    assert "P1 异常" in text           # findings


def test_generate_report_empty(tmp_db):
    r = generate_report(summary="无异常。")
    text = Path(r["report_path"]).read_text(encoding="utf-8")
    assert "本次巡检未产生检查项" in text  # empty-state block
    assert "None" not in text              # P0-3: default() 对 None 无效


def test_report_file_pattern(tmp_db):
    """P1-1: 文件名使用稳定 ID，同秒并发不再互相覆盖。"""
    r = generate_report(summary="x")
    assert re.search(r"report-rpt-[0-9a-f]{12}\.md$", r["report_path"])
    assert r["report_id"].startswith("rpt-")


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
    text = Path(r["report_path"]).read_text(encoding="utf-8")
    assert "<!DOCTYPE html>" in text
    assert "status-anomaly" in text          # styled status
    assert "badge warning" in text           # severity badge


def test_generate_report_invalid_format(tmp_db):
    with pytest.raises(ValueError, match="Unknown report format"):
        generate_report("x", format="pdf")


def test_generate_report_indexes_db(tmp_db):
    r = generate_report(summary="落库校验", scope="P1")
    row = tmp_db.get_report(r["report_id"])
    assert row is not None
    assert row["path"] == r["report_path"]
    assert row["scope"] == "P1"
