"""Shared pytest fixtures."""

from __future__ import annotations

import pytest


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    """Isolated Database on a temp file, with the process-wide singleton
    pointed at it so tools write to the temp DB, not the real one."""
    import config
    from tools import helpers

    db_path = str(tmp_path / "test.db")
    monkeypatch.setattr(config, "DB_PATH", db_path)
    helpers.close_db()  # drop any prior singleton

    db = helpers.get_db()  # the SAME instance tools will use
    yield db
    helpers.close_db()
