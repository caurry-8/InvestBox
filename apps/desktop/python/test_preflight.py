"""Desktop safety checks on temporary synthetic SQLite files only."""

import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from preflight import PreflightError, inspect_database

from app.storage.schema import SCHEMA_DDL


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "fixture.db"
    with closing(sqlite3.connect(path)) as connection:
        for ddl in SCHEMA_DDL:
            connection.execute(ddl)
        connection.execute("INSERT INTO schema_meta VALUES ('schema_version','3')")
        connection.commit()
    return path


def test_valid_database_unchanged(database):
    before = database.read_bytes()
    assert inspect_database(database)["pending_backfills"] is False
    assert database.read_bytes() == before


def test_missing_database_not_created(tmp_path):
    missing = tmp_path / "missing.db"
    with pytest.raises(PreflightError, match="Existing SQLite"):
        inspect_database(missing)
    assert not missing.exists()


def test_old_version_blocks_without_migrating(database):
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("UPDATE schema_meta SET value='2'")
        connection.commit()
    before = database.read_bytes()
    with pytest.raises(PreflightError, match="version mismatch"):
        inspect_database(database)
    assert database.read_bytes() == before


def test_pending_backfill_blocks_without_writing(database):
    with closing(sqlite3.connect(database)) as connection:
        connection.execute(
            "INSERT INTO sync_state(data_type,last_synced_at,sync_status) "
            "VALUES ('universe','2026-01-01','success')"
        )
        connection.commit()
    before = database.read_bytes()
    with pytest.raises(PreflightError, match="Pending backfill"):
        inspect_database(database)
    assert database.read_bytes() == before


def test_missing_schema_blocks(database):
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("DROP TABLE daily_quotes")
        connection.commit()
    with pytest.raises(PreflightError, match="incomplete"):
        inspect_database(database)


def test_wal_is_observed_not_immutable_snapshot(database):
    with closing(sqlite3.connect(database)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("UPDATE schema_meta SET value='2'")
        writer.commit()
        with pytest.raises(PreflightError, match="version mismatch"):
            inspect_database(database)


def test_default_path_matches_existing_analysis_resolution(database, monkeypatch, capsys):
    import preflight

    monkeypatch.setattr(
        preflight,
        "get_settings",
        lambda: SimpleNamespace(stock_provider="sqlite", analysis_port=8000, sqlite_path=""),
    )
    monkeypatch.delenv("INVESTBOX_DB_PATH", raising=False)
    # Preserve the storage module's existing parents[5] convention, using a synthetic path.
    monkeypatch.setattr(
        preflight.storage_connection, "__file__", str(database.parent / "a/b/c/d/e/connection.py")
    )
    monkeypatch.setattr(preflight.storage_connection, "DEFAULT_DB_RELATIVE_PATH", database.name)
    preflight.main()
    assert str(database).replace("\\", "\\\\") in capsys.readouterr().out
