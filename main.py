"""Entry point for the competitor-monitor Agent.

Usage:
    python main.py --repo "facebook/react" --check     # manual check
    python main.py --task "..."                        # arbitrary task
    python main.py --schedule "facebook/react"         # phase 2: daily scheduler
"""

from __future__ import annotations

import argparse
import sys

import config


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Competitor-monitoring Agent (ReAct + Function Calling)"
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
        from agent.core import Agent, AgentError, build_task_message

        message = build_task_message(args.repo, args.task)
        try:
            agent = Agent()
            result = agent.run(message)
        except AgentError as e:
            print(f"Agent failed: {e}", file=sys.stderr)
            return 1
        print("\n" + "-" * 60)
        print(result)
        return 0

    print("Nothing to do. Use --repo/--check for a manual check, or --schedule REPO.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
