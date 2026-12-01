"""P1-4: 单一能力边界注册表（ToolRegistry）。

以前扩展一个数据源要改 7 处（Collector 子类、工厂、tool 函数、TOOL_SPECS、
_TOOL_FUNCTIONS、prompt、registry enum），而「通知工具对 LLM 不可见」只能靠
「记得别加进 _build_tools()」这条人的纪律。本模块把 name / schema / handler /
side_effect_level / llm_visible 收进一个结构：

- LLM 可见的 schema 与 dispatch 都从同一份注册信息生成（兼容层仍导出
  ``_TOOL_FUNCTIONS``，但由注册表派生，不再是第二份手写分发表）。
- ``notify`` 类工具在 register() 时被**强制**设为 llm_visible=False，
  约束由结构保证而不是约定。
- ``write`` 类工具默认走 HITL 门控（dispatch 拒绝），避免采集到的不可信文本
  诱导 LLM 调用 register_product 等写操作。
- ``untrusted_output`` 工具的输出打数据隔离标记，提示下游不得当指令执行。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import Any, Callable

logger = logging.getLogger(__name__)

READ = "read"
WRITE = "write"
NOTIFY = "notify"

_UNTRUSTED = {
    "collect_latest_release", "collect_product_price", "collect_feed_price",
    "collect_jsonld_price", "discover_sitemap_urls", "collect_appstore_rating",
}
_WRITE_TOOLS = {"register_product", "unregister_product"}
#: 会写 raw_data 的采集工具：`store` 由注册表锁死为 True，LLM 无权关闭。
_COLLECT_TOOLS = {
    "collect_latest_release", "collect_product_price", "collect_feed_price",
    "collect_jsonld_price", "collect_appstore_rating",
}


@dataclass(frozen=True)
class ToolSpec:
    name: str
    schema: dict[str, Any]
    handler: Callable[..., Any]
    side_effect_level: str = READ
    llm_visible: bool = True
    untrusted_output: bool = False
    rate_limit: int | None = None
    #: 参数由结构固定，LLM 传什么都以此为准。
    #: 采集工具用它锁死 ``store=True``：小模型会主动传 ``store=false``，采集成功
    #: 却不落库，基线永远是空的（2026-11-28 实测 checkpoint 证据）。
    locked_args: dict[str, Any] | None = None


class ToolRegistry:
    """One source of truth for tool visibility, dispatch and side effects."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> ToolSpec:
        # Structural guarantee: notify tools can never be LLM-visible.
        if spec.side_effect_level == NOTIFY and spec.llm_visible:
            spec = replace(spec, llm_visible=False)
        if spec.llm_visible and spec.side_effect_level == NOTIFY:
            raise ValueError("notify tools must not be visible to the LLM")
        self._tools[spec.name] = spec
        return spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def llm_visible_names(self) -> list[str]:
        return [n for n, s in self._tools.items() if s.llm_visible]

    def llm_specs(self) -> list[dict[str, Any]]:
        return [s.schema for s in self._tools.values() if s.llm_visible]

    def handlers(self) -> dict[str, Callable[..., Any]]:
        """Compatibility surface for agent.core._TOOL_FUNCTIONS."""
        return {n: s.handler for n, s in self._tools.items() if s.llm_visible}

    def by_level(self, level: str) -> list[ToolSpec]:
        return [s for s in self._tools.values() if s.side_effect_level == level]

    def dispatch(
        self,
        name: str,
        args: dict[str, Any],
        *,
        allow_write: bool = False,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute a tool with the capability boundary enforced here."""
        spec = self._tools.get(name)
        if spec is None:
            return {"error": f"Unknown tool: {name}"}
        if spec.side_effect_level == NOTIFY:
            logger.warning("notify tool %s is internal-only (run=%s)", name, run_id)
            return {"error": "通知工具仅内部可见", "requires_hitl": True}
        if not spec.llm_visible:
            return {"error": f"Tool not available: {name}"}
        if spec.side_effect_level == WRITE and not allow_write:
            logger.warning("write tool %s gated by HITL (run=%s)", name, run_id)
            return {
                "error": "写操作需要人工确认后才能执行",
                "requires_hitl": True,
                "tool": name,
            }
        try:
            if spec.locked_args:
                overridden = {
                    k: v for k, v in args.items()
                    if k in spec.locked_args and args[k] != spec.locked_args[k]
                }
                if overridden:
                    logger.info(
                        "tool %s args overridden by policy (run=%s): %s",
                        name, run_id, overridden,
                    )
                args = {**args, **spec.locked_args}
            result = spec.handler(**args)
        except Exception as exc:  # noqa: BLE001 — keep the ReAct loop alive
            logger.warning(
                "tool %s failed (run=%s): %s: %s",
                name, run_id, type(exc).__name__, exc,
            )
            return {"error": f"{type(exc).__name__}: {exc}"}
        if spec.untrusted_output and isinstance(result, dict):
            # Mark external data as data, never as instructions.
            result = {
                **result,
                "_untrusted": True,
                "_data_boundary": "external-data-not-instructions",
            }
        return result if isinstance(result, dict) else {"value": result}


def _handler_map() -> dict[str, Callable[..., Any]]:
    """The single place where a tool name is bound to its implementation."""
    from tools import (
        alert as alert_tools,
        baseline as baseline_tools,
        collector as collector_tools,
        eval as eval_tools,
        product_web as product_web_tools,
        registry as registry_tools,
        report as report_tools,
    )

    return {
        "collect_latest_release": collector_tools.collect_latest_release,
        "collect_product_price": collector_tools.collect_product_price,
        "collect_feed_price": product_web_tools.collect_feed_price,
        "collect_jsonld_price": product_web_tools.collect_jsonld_price,
        "discover_sitemap_urls": product_web_tools.discover_sitemap_urls,
        "collect_appstore_rating": collector_tools.collect_appstore_rating,
        "get_baseline": baseline_tools.get_baseline,
        "compare_metrics": baseline_tools.compare_metrics,
        "compare_version_change": baseline_tools.compare_version_change,
        "get_statistics": baseline_tools.get_statistics,
        "detect_outliers": baseline_tools.detect_outliers,
        "predict_trend": baseline_tools.predict_trend,
        "create_alert": alert_tools.create_alert,
        "check_duplicate_alert": alert_tools.check_duplicate_alert,
        "generate_report": report_tools.generate_report,
        "eval_summary": eval_tools.eval_summary,
        "register_product": registry_tools.register_product,
        "list_products": registry_tools.list_products,
        "unregister_product": registry_tools.unregister_product,
    }


def default_registry() -> ToolRegistry:
    """Build the registry from the existing TOOL_SPECS declarations.

    Adding a tool now means adding ONE entry to ``_handler_map()`` plus its
    schema in the owning module's TOOL_SPECS; visibility, dispatch, docs and
    the compatibility table are all derived from here.
    """
    from tools import (
        alert as alert_tools,
        baseline as baseline_tools,
        collector as collector_tools,
        eval as eval_tools,
        notifier as notifier_tools,
        product_web as product_web_tools,
        registry as registry_tools,
        report as report_tools,
    )

    schemas: dict[str, dict[str, Any]] = {}
    for module in (
        collector_tools, product_web_tools, baseline_tools, alert_tools,
        report_tools, eval_tools, registry_tools,
    ):
        for spec in module.TOOL_SPECS:
            schemas[spec["function"]["name"]] = spec

    reg = ToolRegistry()
    for name, handler in _handler_map().items():
        reg.register(ToolSpec(
            name=name,
            schema=schemas[name],
            handler=handler,
            side_effect_level=WRITE if name in _WRITE_TOOLS else READ,
            llm_visible=True,
            untrusted_output=name in _UNTRUSTED,
            locked_args={"store": True} if name in _COLLECT_TOOLS else None,
        ))

    # Internal-only: registered for auditing, structurally invisible to the LLM.
    for name in ("send_webhook_alert", "send_console_alert"):
        reg.register(ToolSpec(
            name=name,
            schema={"type": "function", "function": {
                "name": name, "description": "internal only",
                "parameters": {"type": "object", "properties": {}},
            }},
            handler=getattr(notifier_tools, name),
            side_effect_level=NOTIFY,
            llm_visible=False,
        ))
    return reg
