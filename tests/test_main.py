"""CLI approval helper tests."""

from __future__ import annotations

import time


def test_cli_approval_timeout_rejects():
    import main

    def delayed_input(prompt: str) -> str:
        time.sleep(0.2)
        return "approve"

    decision = main._prompt_for_approval(
        timeout=0.01,
        input_fn=delayed_input,
        output_fn=lambda message: None,
    )

    assert decision == "rejected"


def test_cli_approval_accepts_immediate_approve():
    import main

    decision = main._prompt_for_approval(
        timeout=1,
        input_fn=lambda prompt: "approve",
        output_fn=lambda message: None,
    )

    assert decision == "approved"


def test_format_cli_alert_includes_explanation():
    from main import format_cli_alert

    text = format_cli_alert({
        "product_id": "github:facebook/react",
        "severity": "critical",
        "detail": "版本回滚",
        "alert_id": 12,
        "escalated": True,
        "explanation": {
            "facts": [{"text": "版本从 v19.2 回退到 v19.1", "evidence_index": 0}],
            "inference": "可能因线上事故回滚",
        },
    })
    assert "github:facebook/react" in text
    assert "[升级]" in text
    assert "🔍 事实" in text
    assert "版本从 v19.2 回退到 v19.1" in text
    assert "💡 推断（未经证实）" in text


def test_format_cli_alert_without_explanation():
    from main import format_cli_alert

    text = format_cli_alert({
        "product_id": "ecommerce:H1", "severity": "critical",
        "detail": "价格暴跌", "alert_id": 3,
    })
    assert "价格暴跌" in text
    assert "🔍 事实" not in text
