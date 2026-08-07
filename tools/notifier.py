"""Notification tools. Phase 1: console only.

Phase 2 will add webhook notifiers (Feishu / DingTalk) behind the same
interface, so the Agent's tool contract stays stable.
"""

from __future__ import annotations

from typing import Any


def send_console_alert(message: str) -> dict[str, Any]:
    """Send an alert message to the console.

    Phase-1 notification channel. Replaced by Feishu/DingTalk webhooks in
    phase 2 without changing the tool interface.

    Args:
        message: the message text to deliver, composed by the Agent
            (e.g. a formatted alert summary).

    Returns:
        {"sent": True, "channel": "console", "message_length": int}
    """
    print("\n" + "=" * 60)
    print("[ALERT NOTIFICATION]")
    print(message)
    print("=" * 60 + "\n")
    return {"sent": True, "channel": "console", "message_length": len(message)}


# --- registrations -------------------------------------------------------

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "send_console_alert",
            "description": (
                "Deliver a notification to the console (phase-1 channel; "
                "webhooks in phase 2). Compose a concise, structured message "
                "summarizing the anomaly. Call once per alert."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": "The message text to deliver",
                    },
                },
                "required": ["message"],
            },
        },
    },
]
