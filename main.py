"""competitor-monitor Agent 的程序入口。

用法:
    python main.py --repo "facebook/react" --check     # 手动巡检
    python main.py --task "..."                        # 自由任务
    python main.py --schedule [--interval-minutes 10]  # 定时调度（每日/分钟间隔）
"""

from __future__ import annotations

import argparse
import queue
import sys
import threading
from typing import Any, Callable

try:
    import config
except ValueError as exc:  # ConfigError: 启动期给出字段名，而不是裸 traceback
    print(f"配置错误: {exc}", file=sys.stderr)
    raise SystemExit(2)


def _prompt_for_approval(
    timeout: float,
    input_fn: Callable[[str], str] | None = None,
    output_fn: Callable[[str], Any] | None = None,
) -> str:
    """Read one CLI approval decision without letting timeout race the input."""
    input_fn = input_fn or input
    output_fn = output_fn or print
    prompt = "发送该告警通知？(approve/reject) [reject]: "

    if timeout <= 0:
        try:
            answer = input_fn(prompt).strip().lower()
        except EOFError:
            answer = ""
        return "approved" if answer in ("approve", "y", "yes") else "rejected"

    response: queue.Queue[str] = queue.Queue(maxsize=1)

    def _read_input() -> None:
        try:
            response.put(input_fn(prompt))
        except EOFError:
            response.put("")

    thread = threading.Thread(
        target=_read_input,
        name="cli-approval-input",
        daemon=True,
    )
    thread.start()

    try:
        answer = response.get(timeout=timeout).strip().lower()
    except queue.Empty:
        output_fn(f"\n(超过 {timeout:.0f}s 未确认，自动拒绝)")
        return "rejected"
    return "approved" if answer in ("approve", "y", "yes") else "rejected"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Competitor-monitoring Agent (langgraph + HITL)"
    )
    parser.add_argument(
        "--repo",
        help='Repository to check, e.g. "facebook/react" (implies --check)',
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Manually trigger one agent check",
    )
    parser.add_argument(
        "--task",
        help="Run a free-form monitoring task (overrides --repo)",
    )
    parser.add_argument(
        "--register",
        nargs=3,
        metavar=("PRODUCT_ID", "SOURCE", "METRIC"),
        help='Register a product for scheduled monitoring, e.g. --register "github:facebook/react" github latest_version (args via --product-args)',
    )
    parser.add_argument(
        "--product-args",
        default="{}",
        help='JSON args for the collector, e.g. \'{"owner": "facebook", "repo": "react"}\'',
    )
    parser.add_argument(
        "--unregister",
        metavar="PRODUCT_ID",
        help="Pause monitoring for a product (keeps history)",
    )
    parser.add_argument(
        "--list-products",
        action="store_true",
        help="List registered products",
    )
    parser.add_argument(
        "--schedule",
        action="store_true",
        help="Start the APScheduler loop for all active registered products",
    )
    parser.add_argument(
        "--schedule-now",
        action="store_true",
        help="Run one check per product immediately after the scheduler starts (in addition to the scheduled loop)",
    )
    parser.add_argument(
        "--interval-minutes",
        type=int,
        default=None,
        metavar="MINUTES",
        help=(
            "Check every N minutes instead of the daily cron "
            "(10 = 10 min, 60 = 1 h, 1440 = 1 d; default reads "
            "SCHEDULE_INTERVAL_MINUTES, 0 keeps the daily cron)"
        ),
    )
    parser.add_argument(
        "--start-now",
        action="store_true",
        help="Anchor interval checks at the scheduler start minute",
    )
    parser.add_argument(
        "--start-at",
        metavar="HH:MM",
        help="Override the fixed clock time used as the daily/interval anchor",
    )
    parser.add_argument(
        "--approval-timeout",
        type=float,
        default=120.0,
        metavar="SECONDS",
        help="How long to wait for human approval of a critical alert before auto-rejecting (default 120s, 0 = wait forever)",
    )
    parser.add_argument(
        "--serve",
        action="store_true",
        help="Start the web console: FastAPI UI + scheduler + HITL queue (localhost only)",
    )
    return parser.parse_args()


def format_cli_alert(alert: dict[str, Any]) -> str:
    """Render one alert for the terminal HITL prompt."""
    from explain.render import render_explanation

    escalated_tag = " [升级]" if alert.get("escalated") else ""
    lines = [
        f"  product: {alert.get('product_id')}{escalated_tag}",
        f"  detail : {alert.get('detail')}",
        f"  alert  : #{alert.get('alert_id', '?')}",
    ]
    block = render_explanation(alert.get("explanation"))
    if block:
        lines.append("")
        lines.extend(f"  {line}" if line else "" for line in block.split("\n"))
    return "\n".join(lines)


def main() -> int:
    args = parse_args()

    # --- registry management ------------------------------------------------
    if args.register:
        import json

        from tools.registry import register_product

        product_id, source, metric = args.register
        try:
            cargs = json.loads(args.product_args)
        except json.JSONDecodeError as e:
            print(f"--product-args must be valid JSON: {e}", file=sys.stderr)
            return 1
        try:
            r = register_product(product_id, source, metric, cargs)
        except ValueError as e:
            print(f"Register failed: {e}", file=sys.stderr)
            return 1
        print(f"Registered: {r}")
        return 0

    if args.unregister:
        from tools.registry import unregister_product

        print(unregister_product(args.unregister))
        return 0

    if args.list_products:
        from tools.registry import list_products

        r = list_products(active_only=False)
        for p in r["products"]:
            print(
                f"{'[active]' if p['active'] else '[paused]'} "
                f"{p['product_id']}  source={p['source']} metric={p['metric']} args={p['args']}"
            )
        print(f"{r['count']} product(s)")
        return 0

    if args.serve:
        import logging

        import uvicorn

        if not config.OPENAI_API_KEY:
            print(
                "OPENAI_API_KEY is not set. Copy .env.example to .env and fill it in.",
                file=sys.stderr,
            )
            return 1
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
        from webapp.app import create_app

        app = create_app()
        print(f"Web console: http://{config.WEB_HOST}:{config.WEB_PORT}  (Ctrl+C to stop)")
        uvicorn.run(app, host=config.WEB_HOST, port=config.WEB_PORT)
        return 0

    if args.schedule:
        # Phase 2 — requires APScheduler (in requirements.txt).
        import logging
        import time

        from agent.core import Agent, AgentError
        from apscheduler.schedulers.blocking import BlockingScheduler
        from scheduler.job import register_jobs, run_daily_check
        from tools.helpers import get_db

        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )

        # Fail fast if the API key is missing — don't start a broken loop.
        try:
            Agent()
        except AgentError as e:
            print(f"Scheduler failed to start: {e}", file=sys.stderr)
            return 1

        products = get_db().list_products(active_only=True)
        scheduler = BlockingScheduler()
        interval_minutes = (
            args.interval_minutes
            if args.interval_minutes is not None
            else config.SCHEDULE_INTERVAL_MINUTES
        )
        start_now = bool(args.start_now or config.SCHEDULE_START_NOW)
        if args.start_now and not interval_minutes:
            print(
                "--start-now requires a positive --interval-minutes or "
                "SCHEDULE_INTERVAL_MINUTES",
                file=sys.stderr,
            )
            return 1
        if args.start_at:
            if args.start_now:
                print(
                    "--start-now and --start-at cannot be used together",
                    file=sys.stderr,
                )
                return 1
            start_now = False
        try:
            description = register_jobs(
                scheduler,
                interval_minutes=interval_minutes,
                start_now=start_now,
                start_at=args.start_at,
            )
        except ValueError as e:
            print(f"Scheduler failed to start: {e}", file=sys.stderr)
            return 1

        if args.schedule_now:
            # Run one check per product immediately, before entering the loop.
            print(f"Running immediate checks for: {', '.join(p['product_id'] for p in products)}")
            for p in products:
                run_daily_check(p)
                time.sleep(1)  # space out GitHub API calls

        print(
            f"Scheduler started for {', '.join(p['product_id'] for p in products)} "
            f"({description}). Ctrl+C to stop."
        )
        try:
            scheduler.start()
        except (KeyboardInterrupt, SystemExit):
            print("\nScheduler stopped.")
        return 0

    # --task / --repo / --check 都是手动巡检入口。--task 单独使用同样要跑，
    # 否则 docstring 与 AGENTS.md 列出的独立用法会落到 "Nothing to do"。
    if args.check or args.repo or args.task:
        from agent.core import Agent, AgentError, ApprovalProvider, build_task_message

        message = build_task_message(args.repo, args.task)

        class CliApproval(ApprovalProvider):
            """Ask the human on the terminal; timeout auto-rejects."""

            def confirm(self, alerts: list[dict[str, Any]]) -> str:
                print("\n" + "=" * 60)
                print(f"[HITL] {len(alerts)} 条 Critical 告警待确认")
                for i, alert in enumerate(alerts, 1):
                    print(f"  --- 告警 {i} ---")
                    print(format_cli_alert(alert))
                print("=" * 60)

                return _prompt_for_approval(args.approval_timeout)

        try:
            agent = Agent()  # HITL is driven by interrupt + resume, no provider needed here
            answer, pending_alerts = agent.run(message)
            if pending_alerts:
                # One or more critical alerts paused the run at the HITL gate.
                # Show all critical alerts, ask for one decision that applies to all.
                decision = CliApproval().confirm(pending_alerts)
                answer = agent.resume(decision == "approved")
        except AgentError as e:
            print(f"Agent failed: {e}", file=sys.stderr)
            return 1
        print("\n" + "-" * 60)
        print(answer)
        return 0

    print(
        "Nothing to do. Use --repo/--check/--task for a manual check, "
        "or --schedule for the scheduled loop.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
