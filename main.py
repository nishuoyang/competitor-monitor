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
        help="Phase 2: start the APScheduler daily loop for REPO",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    if args.schedule:
        # Phase 2 — requires APScheduler (in requirements.txt, not yet used).
        from scheduler.job import register_jobs
        from apscheduler.schedulers.blocking import BlockingScheduler

        scheduler = BlockingScheduler()
        register_jobs(scheduler, [args.schedule])
        print(f"Scheduler started for {args.schedule} (hour={config.SCHEDULE_HOUR}). Ctrl+C to stop.")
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
