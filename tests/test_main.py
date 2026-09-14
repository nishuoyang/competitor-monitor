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
