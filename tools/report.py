"""Report generation tool — renders structured monitoring reports from
Jinja2 templates and writes them to disk.

Reports land in data/reports/ (gitignored). The template lives at
templates/report.md.j2 and can be edited without touching code.
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

import config

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates"
_REPORT_DIR = Path(config.DB_PATH).parent / "reports"


def generate_report(
    summary: str,
    checks: list[dict[str, Any]] | None = None,
    alerts: list[dict[str, Any]] | None = None,
    findings: list[dict[str, Any]] | None = None,
    scope: str | None = None,
) -> dict[str, Any]:
    """Render a structured monitoring report from the Jinja2 template.

    Args:
        summary: one-paragraph executive summary (composed by the Agent).
        checks: list of check rows, each with keys product_id, metric,
            current, baseline, deviation, status.
        alerts: list of alert dicts (product_id, severity, detail).
        findings: list of detailed findings, each {title, body}.
        scope: what was monitored (e.g. "facebook/react, P1001").

    Returns:
        {"report_path": str, "chars": int, "template": str}
    """
    env = Environment(
        loader=FileSystemLoader(str(_TEMPLATE_DIR)),
        autoescape=select_autoescape(["html"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    template = env.get_template("report.md.j2")

    _REPORT_DIR.mkdir(parents=True, exist_ok=True)
    filename = datetime.now().strftime("report-%Y%m%d-%H%M%S.md")
    report_path = _REPORT_DIR / filename

    rendered = template.render(
        generated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        scope=scope,
        summary=summary,
        checks=checks or [],
        alerts=alerts or [],
        findings=findings or [],
    )
    report_path.write_text(rendered, encoding="utf-8")
    return {
        "report_path": str(report_path),
        "chars": len(rendered),
        "template": "report.md.j2",
    }


# --- registrations -------------------------------------------------------

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "generate_report",
            "description": (
                "Generate a structured monitoring report from the Jinja2 "
                "template and save it to data/reports/. Call at the END of "
                "a check: summarize what was monitored, what was found, and "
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
                },
                "required": ["summary"],
            },
        },
    },
]
