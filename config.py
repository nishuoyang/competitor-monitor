"""Central configuration for the competitor monitor agent.

All settings are read from environment variables first (see .env.example),
falling back to the defaults below.
"""

import os

from dotenv import load_dotenv

load_dotenv()

# --- OpenAI ---
OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
OPENAI_BASE_URL: str = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
OPENAI_MAX_TOKENS: int = int(os.getenv("OPENAI_MAX_TOKENS", "1024"))

# --- SQLite ---
DB_PATH: str = os.getenv("DB_PATH", os.path.join(os.path.dirname(__file__), "data", "monitor.db"))

# --- Anomaly thresholds ---
# Current value deviates from baseline by more than this ratio -> alert.
THRESHOLD_RATIO: float = float(os.getenv("THRESHOLD_RATIO", "0.1"))
# Duplicate alerts of the same type for the same product are suppressed within this window (hours).
DEDUP_WINDOW_HOURS: int = int(os.getenv("DEDUP_WINDOW_HOURS", "24"))

# --- GitHub ---
# Optional. Without a token, unauthenticated requests are used (rate limit ~60 req/h).
GITHUB_TOKEN: str = os.getenv("GITHUB_TOKEN", "")

# --- Webhook notifications (Feishu / DingTalk) ---
# Feishu custom bot webhook URL, e.g.
# https://open.feishu.cn/open-apis/bot/v2/hook/xxxx (optional secret for signing)
FLYBOOK_WEBHOOK_URL: str = os.getenv("FLYBOOK_WEBHOOK_URL", "")
FLYBOOK_WEBHOOK_SECRET: str = os.getenv("FLYBOOK_WEBHOOK_SECRET", "")
# DingTalk custom bot webhook URL, e.g.
# https://oapi.dingtalk.com/robot/send?access_token=xxxx (optional secret)
DINGTALK_WEBHOOK_URL: str = os.getenv("DINGTALK_WEBHOOK_URL", "")
DINGTALK_WEBHOOK_SECRET: str = os.getenv("DINGTALK_WEBHOOK_SECRET", "")

# --- Scheduling ---
SCHEDULE_HOUR: int = int(os.getenv("SCHEDULE_HOUR", "9"))
SCHEDULE_MINUTE: int = int(os.getenv("SCHEDULE_MINUTE", "0"))
# Run one check per repo immediately when the scheduler starts.
SCHEDULE_RUN_ON_START: bool = os.getenv("SCHEDULE_RUN_ON_START", "0") == "1"
