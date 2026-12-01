"""竞品监控 Agent 的集中配置。

所有配置项优先从环境变量读取（参见 .env.example），未设置时回退到默认值。
P2-6：数值/枚举项走显式校验层，坏值会报出**字段名**而不是抛裸 ValueError。
"""

from __future__ import annotations

import os
from typing import Any

from dotenv import load_dotenv

load_dotenv()


class ConfigError(ValueError):
    """配置值非法，消息里一定带上具体字段名。"""


def _int_env(name: str, default: int, *, lo: int | None = None,
             hi: int | None = None) -> int:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"配置项 {name} 必须是整数，当前值 {raw!r}") from exc
    if lo is not None and value < lo:
        raise ConfigError(f"配置项 {name} 必须 >= {lo}，当前值 {value}")
    if hi is not None and value > hi:
        raise ConfigError(f"配置项 {name} 必须 <= {hi}，当前值 {value}")
    return value


def _float_env(name: str, default: float, *, lo: float | None = None) -> float:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"配置项 {name} 必须是数字，当前值 {raw!r}") from exc
    if lo is not None and value < lo:
        raise ConfigError(f"配置项 {name} 必须 >= {lo}，当前值 {value}")
    return value


def _bool_env(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _choice_env(name: str, default: str, choices: tuple[str, ...]) -> str:
    value = os.getenv(name) or default
    if value not in choices:
        raise ConfigError(
            f"配置项 {name} 必须是 {choices} 之一，当前值 {value!r}"
        )
    return value


def describe_config_error(exc: Exception) -> str:
    """Single place to render a config failure for CLI startup."""
    return f"配置错误: {exc}"


# --- OpenAI ---
OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
OPENAI_BASE_URL: str = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
OPENAI_MAX_TOKENS: int = _int_env("OPENAI_MAX_TOKENS", 1024, lo=1)


def _is_local_llm_endpoint(base_url: str) -> bool:
    """Whether the LLM endpoint runs on this machine (Ollama / vLLM / LM Studio).

    Local inference is slower per call and serializes concurrent requests on
    one GPU, so it needs a longer timeout and a smaller worker pool than a
    hosted API. Detecting it here keeps a clean clone working without config.
    """
    lowered = (base_url or "").lower()
    return any(
        host in lowered
        for host in ("127.0.0.1", "localhost", "0.0.0.0", "[::1]")
    )


_LLM_IS_LOCAL = _is_local_llm_endpoint(OPENAI_BASE_URL)

# LLM 网络调用超时（秒）。默认按端点自适应：云端 API 60s（快速失败，别占满
# 线程池）；本地推理（Ollama 等）单次生成常超过 60s，并发时还会在 GPU 上排队，
# 300s 才是安全值。可用 LLM_TIMEOUT_SECONDS 显式覆盖。
LLM_TIMEOUT_SECONDS: float = _float_env(
    "LLM_TIMEOUT_SECONDS", 300.0 if _LLM_IS_LOCAL else 60.0, lo=1.0
)
# SDK 重试次数。云端 provider 偶发抖动可加大；本地超时重试代价高（要再排一次
# 队），默认 2 次让「偶发一次超时」能自愈，又不至于卡太久。
LLM_MAX_RETRIES: int = _int_env("LLM_MAX_RETRIES", 2, lo=0, hi=10)
# 同时执行的巡检数。本地单卡模型并发只会互相排队、把每次调用拖过超时线，
# 因此默认串行；云端 API 可放宽到 4。
CHECK_MAX_WORKERS: int = _int_env(
    "CHECK_MAX_WORKERS", 1 if _LLM_IS_LOCAL else 4, lo=1, hi=16
)

# --- SQLite ---
DB_PATH: str = os.getenv(
    "DB_PATH", os.path.join(os.path.dirname(__file__), "data", "monitor.db")
)

# --- Anomaly thresholds ---
THRESHOLD_RATIO: float = _float_env("THRESHOLD_RATIO", 0.1, lo=0.0)
DEDUP_WINDOW_HOURS: int = _int_env("DEDUP_WINDOW_HOURS", 24, lo=1)

# --- GitHub ---
GITHUB_TOKEN: str = os.getenv("GITHUB_TOKEN", "")

# --- Webhook notifications (Feishu / DingTalk) ---
FLYBOOK_WEBHOOK_URL: str = os.getenv("FLYBOOK_WEBHOOK_URL", "")
FLYBOOK_WEBHOOK_SECRET: str = os.getenv("FLYBOOK_WEBHOOK_SECRET", "")
DINGTALK_WEBHOOK_URL: str = os.getenv("DINGTALK_WEBHOOK_URL", "")
DINGTALK_WEBHOOK_SECRET: str = os.getenv("DINGTALK_WEBHOOK_SECRET", "")

# --- Scheduling ---
SCHEDULE_HOUR: int = _int_env("SCHEDULE_HOUR", 9, lo=0, hi=23)
SCHEDULE_MINUTE: int = _int_env("SCHEDULE_MINUTE", 0, lo=0, hi=59)
SCHEDULE_INTERVAL_MINUTES: int = _int_env("SCHEDULE_INTERVAL_MINUTES", 0, lo=0)
SCHEDULE_START_NOW: bool = _bool_env("SCHEDULE_START_NOW", False)
# 注：曾有一个零引用的「启动即巡检」开关（死配置），P2-6 已删除；
# 该功能现在由 CLI 的 --schedule-now 显式控制。

# --- Web console ---
WEB_HOST: str = os.getenv("WEB_HOST", "127.0.0.1")
WEB_PORT: int = _int_env("WEB_PORT", 8000, lo=1, hi=65535)
HITL_TIMEOUT_MINUTES: int = _int_env("HITL_TIMEOUT_MINUTES", 30, lo=1)

# --- Alert explanation ---
EXPLAIN_ENABLED: bool = _bool_env("EXPLAIN_ENABLED", True)
EXPLAIN_SEARCH_PROVIDER: str = os.getenv("EXPLAIN_SEARCH_PROVIDER", "")
EXPLAIN_SEARCH_API_KEY: str = os.getenv("EXPLAIN_SEARCH_API_KEY", "")
# 解释节点专用的 reasoning_effort。留空 = 不传该参数（云端默认行为不变）。
# 本地 Ollama 的 thinking 模型（如 qwen3.5:4b-32k）会把 max_tokens 全耗在
# reasoning 上导致 content 为空，设成 "none" 可关闭思考、正常输出 JSON。
# 仅作用于 explain/generator.py 的裸补全调用，不影响 Agent 的 ReAct 工具调用。
EXPLAIN_REASONING_EFFORT: str = os.getenv("EXPLAIN_REASONING_EFFORT", "")

# --- Notification audit ---
NOTIFICATION_MESSAGE_MAX: int = 2000

# --- Run identity & cost (P1-3 / P2-1) ---
BASELINE_CONTEXT_MAX_VALUES: int = _int_env("BASELINE_CONTEXT_MAX_VALUES", 200, lo=1)

# --- Service API (docs/api-spec.md 6.1) ---
# 幂等键 / run 记录的保留时长。超过后幂等键可被重新占用，由 cleanup 清理。
RUN_TTL_HOURS: int = _int_env("RUN_TTL_HOURS", 24, lo=1)

# --- Service API security (docs/api-spec.md 6.5) ---
# /v1 面向外部调用方：鉴权**默认开启**，且没配 API_KEYS 时失败关闭（一律 401），
# 绝不默默放行。这与 WEB_AUTH_ENABLED 默认关闭是相反的选择——那边绑
# 127.0.0.1、面向本机浏览器；这边给任何调用方用。两者默认值不同不是不一致。
API_AUTH_ENABLED: bool = _bool_env("API_AUTH_ENABLED", True)
# 逗号分隔的多 key；只认证不区分身份（单机语义，不做多租户）。
API_KEYS: str = os.getenv("API_KEYS", "")
API_RATE_LIMIT_PER_MINUTE: int = _int_env("API_RATE_LIMIT_PER_MINUTE", 120, lo=1)

# --- Data retention (P2-2) ---
RAW_DATA_TTL_DAYS: int = _int_env("RAW_DATA_TTL_DAYS", 90, lo=1)

# --- Scheduler policy (P2-3) ---
SCHEDULE_HITL_POLICY: str = _choice_env(
    "SCHEDULE_HITL_POLICY", "auto_approve",
    ("auto_approve", "auto_reject", "web_queue"),
)
SCHEDULE_MISFIRE_GRACE_SECONDS: int = _int_env(
    "SCHEDULE_MISFIRE_GRACE_SECONDS", 300, lo=1
)

# --- Outbound SSRF protection (P2-4) ---
# Comma-separated host allowlist; empty = any public host is allowed.
OUTBOUND_HOST_ALLOWLIST: str = os.getenv("OUTBOUND_HOST_ALLOWLIST", "")
# DNS resolution is opt-in so offline tests never need network access.
OUTBOUND_RESOLVE_DNS: bool = _bool_env("OUTBOUND_RESOLVE_DNS", False)

# --- Web console security (P2-4) ---
# Local demo keeps all controls OFF by default; set WEB_AUTH_ENABLED=1 for
# token auth + CSRF + rate limiting on anything beyond 127.0.0.1.
WEB_AUTH_ENABLED: bool = _bool_env("WEB_AUTH_ENABLED", False)
WEB_AUTH_TOKEN: str = os.getenv("WEB_AUTH_TOKEN", "")
WEB_CSRF_ENABLED: bool = _bool_env("WEB_CSRF_ENABLED", False)
WEB_RATE_LIMIT_PER_MINUTE: int = _int_env("WEB_RATE_LIMIT_PER_MINUTE", 120, lo=1)
