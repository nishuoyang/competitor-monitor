"""Entry point for the competitor-monitor Agent.

Usage:
    python main.py --repo "facebook/react" --check     # manual check
    python main.py --task "..."                        # arbitrary task
    python main.py --schedule "facebook/react"         # phase 2: daily scheduler
"""

from __future__ import annotations

from __future__ import annotations

import argparse
import sys
from typing import Any

import config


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
        "--schedule",
        metavar="REPO",
        nargs="+",
        help='Phase 2: start the daily APScheduler loop. Accepts multiple repos, e.g. --schedule "facebook/react" "vercel/next.js"',
    )
    parser.add_argument(
        "--schedule-now",
        action="store_true",
        help="Run one check per repo immediately after the scheduler starts (in addition to the daily cron)",
    )
    parser.add_argument(
        "--approval-timeout",
        type=float,
        default=120.0,
        metavar="SECONDS",
        help="How long to wait for human approval of a critical alert before auto-rejecting (default 120s, 0 = wait forever)",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    if args.schedule:
        # Phase 2 — requires APScheduler (in requirements.txt).
        import logging
        import time

        from agent.core import Agent, AgentError
        from apscheduler.schedulers.blocking import BlockingScheduler
        from scheduler.job import register_jobs, run_daily_check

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

        scheduler = BlockingScheduler()
        register_jobs(scheduler, args.schedule)

        if args.schedule_now:
            # Run one check per repo immediately, before entering the loop.
            print(f"Running immediate checks for: {', '.join(args.schedule)}")
            for repo in args.schedule:
                run_daily_check(repo)
                time.sleep(1)  # space out GitHub API calls

        print(
            f"Scheduler started for {', '.join(args.schedule)} "
            f"(daily at {config.SCHEDULE_HOUR:02d}:{config.SCHEDULE_MINUTE:02d}). Ctrl+C to stop."
        )
        try:
            scheduler.start()
        except (KeyboardInterrupt, SystemExit):
            print("\nScheduler stopped.")
        return 0

    if args.check or args.repo:
        from agent.core import Agent, AgentError, ApprovalProvider, build_task_message

        message = build_task_message(args.repo, args.task)

        class CliApproval(ApprovalProvider):
            """Ask the human on the terminal; timeout auto-rejects."""

            def confirm(self, alert: dict[str, Any]) -> str:
                from threading import Timer

                print("\n" + "=" * 60)
                print("[HITL] Critical 告警待确认")
                print(f"  product: {alert.get('product_id')}")
                print(f"  detail : {alert.get('detail')}")
                print("=" * 60)

                result: list[str] = []

                def _auto_reject() -> None:
                    result.append("rejected")
                    print(
                        f"\n(超过 {args.approval_timeout:.0f}s 未确认，自动拒绝)"
                    )

                timer: Timer | None = None
                if args.approval_timeout > 0:
                    timer = Timer(args.approval_timeout, _auto_reject)
                    timer.daemon = True
                    timer.start()

                try:
                    answer = input("发送该告警通知？(approve/reject) [reject]: ").strip().lower()
                except EOFError:
                    answer = ""
                if timer:
                    timer.cancel()
                if answer in ("approve", "y", "yes"):
                    return "approved"
                return "rejected" if not result else result[0]

        try:
            agent = Agent()  # HITL is driven by interrupt + resume, no provider needed here
            answer, pending = agent.run(message)
            if pending:
                # A critical alert paused the run at the HITL gate.
                # Ask the human, then feed the decision back via resume().
                decision = CliApproval().confirm(pending)
                answer = agent.resume(decision == "approved")
        except AgentError as e:
            print(f"Agent failed: {e}", file=sys.stderr)
            return 1
        print("\n" + "-" * 60)
        print(answer)
        return 0

    print("Nothing to do. Use --repo/--check for a manual check, or --schedule REPO.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
