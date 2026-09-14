"""竞品监控 Agent 的集中配置。

所有配置项优先从环境变量读取（参见 .env.example），
未设置时回退到下面的默认值。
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
# 0 = fixed daily cron at SCHEDULE_HOUR:SCHEDULE_MINUTE.
# >0 = repeat every N minutes (60 = hourly, 1440 = daily).
SCHEDULE_INTERVAL_MINUTES: int = int(os.getenv("SCHEDULE_INTERVAL_MINUTES", "0"))
# 1 = anchor interval checks at the scheduler start minute;
# 0 = anchor at SCHEDULE_HOUR:SCHEDULE_MINUTE.
SCHEDULE_START_NOW: bool = os.getenv("SCHEDULE_START_NOW", "0") == "1"
# Run one check per repo immediately when the scheduler starts.
SCHEDULE_RUN_ON_START: bool = os.getenv("SCHEDULE_RUN_ON_START", "0") == "1"

# --- Web console ---
WEB_HOST: str = os.getenv("WEB_HOST", "127.0.0.1")
WEB_PORT: int = int(os.getenv("WEB_PORT", "8000"))
# Critical alerts awaiting human confirmation auto-reject after this many minutes.
HITL_TIMEOUT_MINUTES: int = int(os.getenv("HITL_TIMEOUT_MINUTES", "30"))

# --- Alert explanation ---
# 1 = explain every alert that is actually pushed (facts + inference).
# 0 disables the explain node entirely (cost kill switch).
EXPLAIN_ENABLED: bool = os.getenv("EXPLAIN_ENABLED", "1") == "1"
# Empty = external search disabled. See explain/search.py for the provider
# interface; registering a provider is a one-line change.
EXPLAIN_SEARCH_PROVIDER: str = os.getenv("EXPLAIN_SEARCH_PROVIDER", "")
EXPLAIN_SEARCH_API_KEY: str = os.getenv("EXPLAIN_SEARCH_API_KEY", "")

# --- Notification audit ---
# notification_logs.message is truncated to this length before insert.
NOTIFICATION_MESSAGE_MAX: int = 2000
