"""报告生成工具 —— 用 Jinja2 模板渲染结构化监控报告并写入磁盘 + DB。

报告输出到 data/reports/。模板位于 templates/，可独立编辑而无需改动代码。
每份报告有一个稳定 ID（rpt-<hex>）：文件名不再依赖秒级时间戳，
同一秒的两次并发巡检不会互相覆盖；DB 的 reports 表让产物在 Web 中可见。
"""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

import config
from tools.helpers import get_db

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates"
_REPORT_DIR = Path(config.DB_PATH).parent / "reports"


def _new_report_id() -> str:
    """Stable, collision-resistant ID; independent of wall-clock second."""
    return "rpt-" + uuid.uuid4().hex[:12]


def generate_report(
    summary: str,
    checks: list[dict[str, Any]] | None = None,
    alerts: list[dict[str, Any]] | None = None,
    findings: list[dict[str, Any]] | None = None,
    scope: str | None = None,
    format: str = "md",
) -> dict[str, Any]:
    """Render a structured monitoring report, save it, and index it in DB.

    Args:
        summary: one-paragraph executive summary (composed by the Agent).
        checks: list of check rows, each with keys product_id, metric,
            current, baseline, deviation, status.
        alerts: list of alert dicts (product_id, severity, detail).
        findings: list of detailed findings, each {title, body}.
        scope: what was monitored (e.g. "facebook/react, P1001").
        format: "md" (markdown, default) or "html" (styled, shareable).

    Returns:
        {"report_id", "report_path", "chars", "template", "format"}
    """
    if format not in ("md", "html"):
        raise ValueError(f"Unknown report format: {format!r} (use 'md' or 'html')")

    env = Environment(
        loader=FileSystemLoader(str(_TEMPLATE_DIR)),
        autoescape=select_autoescape(["html"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    template_name = "report.md.j2" if format == "md" else "report.html.j2"
    template = env.get_template(template_name)

    _REPORT_DIR.mkdir(parents=True, exist_ok=True)
    ext = format  # "md" or "html"
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    report_id = _new_report_id()
    filename = f"report-{report_id}.{ext}"
    report_path = _REPORT_DIR / filename

    rendered = template.render(
        generated_at=generated_at,
        scope=scope,
        summary=summary,
        checks=checks or [],
        alerts=alerts or [],
        findings=findings or [],
    )
    report_path.write_text(rendered, encoding="utf-8")

    product_ids = sorted({
        str(c.get("product_id")) for c in (checks or []) if c.get("product_id")
    })
    get_db().insert_report(
        report_id=report_id,
        format=format,
        path=str(report_path),
        scope=scope,
        summary=summary,
        product_id=", ".join(product_ids) or None,
        generated_at=generated_at,
        checks=checks,
        alerts=alerts,
        findings=findings,
    )
    return {
        "report_id": report_id,
        "report_path": str(report_path),
        "chars": len(rendered),
        "template": template_name,
        "format": format,
    }


# --- backfill -------------------------------------------------------------

def _extract_scope(text: str, fmt: str) -> str | None:
    pattern = r"巡检范围[：:]\s*([^\s　<]+)"
    m = re.search(pattern, text)
    value = m.group(1).strip() if m else None
    if value in (None, "", "None", "-"):
        return None
    return value


def _extract_summary(text: str, fmt: str) -> str:
    if fmt == "md":
        m = re.search(r"##\s*执行摘要\s*\n+(.+?)(?:\n##|\Z)", text, re.S)
        return m.group(1).strip()[:500] if m else ""
    m = re.search(r"<section>\s*<h2>执行摘要</h2>\s*<p>(.*?)</p>", text, re.S)
    return re.sub(r"<[^>]+>", "", m.group(1)).strip()[:500] if m else ""


def _extract_generated_at(text: str, fmt: str) -> str | None:
    m = re.search(r"生成时间[：:]\s*(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})", text)
    return m.group(1).replace("T", " ") if m else None


def backfill_reports(report_dir: Path | None = None) -> dict[str, int]:
    """Index historical report files that predate the reports table.

    Idempotent: UNIQUE(path) plus an explicit existence check means a second
    call inserts nothing. Deterministic IDs are derived from the file path so
    a rebuilt DB re-indexes files under the same IDs.
    """
    directory = Path(report_dir) if report_dir is not None else _REPORT_DIR
    db = get_db()
    if not directory.exists():
        return {"inserted": 0, "total": db.count_reports()}

    inserted = 0
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.suffix not in (".md", ".html"):
            continue
        path_str = str(path)
        if db.report_path_exists(path_str):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        fmt = "html" if path.suffix == ".html" else "md"
        generated_at = (
            _extract_generated_at(text, fmt)
            or datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
        )
        db.insert_report(
            report_id="rpt-" + hashlib.md5(path_str.encode("utf-8")).hexdigest()[:12],
            format=fmt,
            path=path_str,
            scope=_extract_scope(text, fmt),
            summary=_extract_summary(text, fmt),
            product_id=None,
            generated_at=generated_at,
            created_at=generated_at,
        )
        inserted += 1
    return {"inserted": inserted, "total": db.count_reports()}


# --- registrations -------------------------------------------------------

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "generate_report",
            "description": (
                "Generate a structured monitoring report from the Jinja2 "
                "template, save it to data/reports/ and index it in the "
                "reports table (stable report_id). Call at the END of a "
                "check: summarize what was monitored, what was found, and "
                "any alerts raised."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {
                        "type": "string",
                        "description": "One-paragraph executive summary",
                    },
                    "checks": {
                        "type": "array",
                        "description": (
                            "Check rows: [{product_id, metric, current, "
                            "baseline, deviation, status}]"
                        ),
                        "items": {"type": "object"},
                    },
                    "alerts": {
                        "type": "array",
                        "description": "Alert dicts: [{product_id, severity, detail}]",
                        "items": {"type": "object"},
                    },
                    "findings": {
                        "type": "array",
                        "description": "Detailed findings: [{title, body}]",
                        "items": {"type": "object"},
                    },
                    "scope": {
                        "type": "string",
                        "description": "What was monitored, e.g. facebook/react",
                    },
                    "format": {
                        "type": "string",
                        "enum": ["md", "html"],
                        "description": "Report format: md (default) or html (styled, for sharing)",
                    },
                },
                "required": ["summary"],
            },
        },
    },
]
