"""Portable storage permissions, tested only against temporary synthetic SQLite files."""

import sqlite3

import pytest

from app.config import Settings
from app.deps import _resolve_database
from app.storage.connection import Database


def test_read_only_initialize_and_queries_never_modify_database(tmp_path):
    path = tmp_path / "test.db"
    with Database(path):
        pass
    before = path.read_bytes()
    with Database(path, read_only=True) as database, database.connect() as connection:
        assert connection.query_one("SELECT value FROM schema_meta")[0] == "3"
        for sql in (
            "UPDATE schema_meta SET value='9'",
            "CREATE TABLE forbidden (id INTEGER)",
            "DELETE FROM stocks",
        ):
            with pytest.raises(sqlite3.OperationalError, match="readonly|read-only"):
                connection.execute(sql)
    assert not database.is_initialized
    assert path.read_bytes() == before


def test_read_only_missing_database_is_not_created(tmp_path):
    path = tmp_path / "missing" / "missing.db"
    with pytest.raises(sqlite3.OperationalError):
        Database(path, read_only=True).initialize()
    assert not path.parent.exists()


def test_read_only_rejects_old_version_without_migrating(tmp_path):
    path = tmp_path / "test.db"
    with Database(path) as database, database.connect() as connection:
        connection.execute("UPDATE schema_meta SET value='2'")
    before = path.read_bytes()
    with pytest.raises(sqlite3.DatabaseError, match="version mismatch"):
        Database(path, read_only=True).initialize()
    assert path.read_bytes() == before


def test_factory_applies_read_only_to_all_providers(tmp_path):
    path = tmp_path / "test.db"
    with Database(path):
        pass
    settings = Settings(_env_file=None, sqlite_path=str(path), sqlite_read_only=True)
    with (
        _resolve_database(settings) as database,
        database.connect() as connection,
        pytest.raises(sqlite3.OperationalError, match="readonly|read-only"),
    ):
        connection.execute("UPDATE schema_meta SET value='4'")
