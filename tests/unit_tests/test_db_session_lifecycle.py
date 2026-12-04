"""Tests for the bounded ``session_unit`` persistence primitive."""

import pytest
from sqlalchemy import text

from mealie.db.db_setup import session_unit


def test_session_unit_commits_on_success() -> None:
    with session_unit() as session:
        session.execute(text("CREATE TABLE IF NOT EXISTS bench_session_unit_ok (id INTEGER PRIMARY KEY)"))
        session.execute(text("INSERT INTO bench_session_unit_ok (id) VALUES (1)"))

    # The commit at block exit made the write visible to a new session.
    with session_unit() as session:
        count = session.execute(text("SELECT count(*) FROM bench_session_unit_ok")).scalar_one()
        assert count == 1

    with session_unit() as session:
        session.execute(text("DROP TABLE bench_session_unit_ok"))


def test_session_unit_rolls_back_on_exception() -> None:
    # Create the table in a committed setup unit first (SQLite's legacy
    # transaction control auto-commits DDL, so DDL atomicity is not what this
    # primitive guarantees across the supported test backends).
    with session_unit() as session:
        session.execute(text("CREATE TABLE IF NOT EXISTS bench_session_unit_rb (id INTEGER)"))

    with pytest.raises(RuntimeError, match="boom"):
        with session_unit() as session:
            session.execute(text("INSERT INTO bench_session_unit_rb (id) VALUES (1)"))
            # Simulate a failure inside the business operation: the write must
            # roll back together with the rest of the unit.
            raise RuntimeError("boom")

    with session_unit() as session:
        count = session.execute(text("SELECT count(*) FROM bench_session_unit_rb")).scalar_one()
        assert count == 0

    with session_unit() as session:
        session.execute(text("DROP TABLE bench_session_unit_rb"))
