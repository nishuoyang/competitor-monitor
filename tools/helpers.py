"""Shared helpers for tool modules.

Tools access the database through :func:`get_db` so that a single
connection is shared across the whole process.
"""

from __future__ import annotations

import threading

import config
from storage.database import Database

_db: Database | None = None
_db_lock = threading.Lock()


def get_db() -> Database:
    """Return the process-wide Database instance (lazily initialized)."""
    global _db
    if _db is None:
        with _db_lock:
            if _db is None:
                _db = Database(config.DB_PATH)
    return _db


def close_db() -> None:
    """Close the shared database connection, if open."""
    global _db
    with _db_lock:
        if _db is not None:
            _db.close()
            _db = None
