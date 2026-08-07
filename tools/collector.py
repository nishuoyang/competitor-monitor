"""Data-collection tools. One tool per registered collector."""

from __future__ import annotations

from typing import Any

import config
from collectors.base import CollectorError, create_collector
from storage.database import Database
from tools import helpers


def collect_latest_release(
    owner: str, repo: str, store: bool = True
) -> dict[str, Any]:
    """Collect the latest GitHub release of a repository.

    Fetches the newest release via the GitHub REST API and stores it in
    raw_data for later baseline comparison.

    Args:
        owner: GitHub user or organization name (e.g. "facebook").
        repo: repository name (e.g. "react").
        store: whether to persist the observation into raw_data.

    Returns:
        Observation dict:
        {"product_id", "metric", "value", "collected_at", "extras"},
        extras containing release_time, release_notes and html_url.
    """
    db = helpers.get_db()
    collector = create_collector("github")
    obs = collector.collect(owner=owner, repo=repo)
    if store:
        db.insert_raw(
            obs["product_id"], obs["metric"], obs["value"], obs["collected_at"]
        )
    return obs


def collect_appstore_rating(app_id: str, store: bool = True) -> dict[str, Any]:
    """Collect the average user rating of an App Store app. (Phase 2)

    Args:
        app_id: numeric Apple App Store app ID (e.g. "284882215").
        store: whether to persist the observation into raw_data.

    Returns:
        Observation dict, or raises if the collector is not implemented.
    """
    db = helpers.get_db()
    collector = create_collector("appstore")
    obs = collector.collect(app_id=app_id)
    if store:
        db.insert_raw(
            obs["product_id"], obs["metric"], obs["value"], obs["collected_at"]
        )
    return obs


# --- registrations -------------------------------------------------------

# (tool name, description, parameters). `config` imported for side-effect-free
# future threshold wiring; kept for phase-2 schedule-aware collectors.
TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "collect_latest_release",
            "description": (
                "Collect the latest GitHub release of a repository (version, "
                "publish time, release notes). Use this to fetch current "
                "competitor release data."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "owner": {
                        "type": "string",
                        "description": "GitHub user or organization, e.g. facebook",
                    },
                    "repo": {
                        "type": "string",
                        "description": "Repository name, e.g. react",
                    },
                },
                "required": ["owner", "repo"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "collect_appstore_rating",
            "description": (
                "Collect the current average App Store rating of an app. "
                "NOT IMPLEMENTED yet — raises an error; reserved for phase 2."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "app_id": {
                        "type": "string",
                        "description": "Apple App Store numeric app ID",
                    },
                },
                "required": ["app_id"],
            },
        },
    },
]
