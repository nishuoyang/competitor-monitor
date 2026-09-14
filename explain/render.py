"""把解释渲染成消息段落 —— 推送与 CLI 共用，保证两处一致。"""

from __future__ import annotations

from typing import Any


def render_explanation(explanation: dict[str, Any] | None) -> str:
    """Render facts + inference, or "" when there is nothing to show.

    The "推断（未经证实）" label is added by code, never by the model.
    """
    if not explanation:
        return ""
    lines: list[str] = []
    facts = explanation.get("facts") or []
    rendered_facts = [
        f"- {str(f.get('text', '')).strip()}"
        for f in facts
        if isinstance(f, dict) and str(f.get("text", "")).strip()
    ]
    if rendered_facts:
        lines.append("🔍 事实")
        lines.extend(rendered_facts)
    inference = str(explanation.get("inference", "") or "").strip()
    if inference:
        if lines:
            lines.append("")
        lines.append("💡 推断（未经证实）")
        lines.append(inference)
    return "\n".join(lines)
