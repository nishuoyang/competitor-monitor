"""Shared pytest fixtures."""

from __future__ import annotations

import pytest


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    """Isolated Database on a temp file, with the process-wide singleton
    pointed at it so tools write to the temp DB, not the real one."""
    import config
    from storage.database import Database
    from tools import helpers

    db_path = str(tmp_path / "test.db")
    # Point the lazy singleton at the temp DB for this test.
    monkeypatch.setattr(config, "DB_PATH", db_path)
    helpers.close_db()  # drop any prior singleton

    db = Database(db_path)
    yield db
    helpers.close_db()
