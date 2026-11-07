"""Read-only desktop startup check. Never imports app.main or calls Database.initialize()."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from app.config import get_settings
from app.storage import connection as storage_connection
from app.storage.schema import COLUMN_BACKFILLS, SCHEMA_DDL, SCHEMA_VERSION


class PreflightError(Exception):
    """Safe, fixed diagnostic text without configuration values."""


def inspect_database(path: Path) -> dict[str, object]:
    if not path.is_file():
        raise PreflightError("Existing SQLite database is required; no database will be created")
    # mode=ro observes WAL; immutable could silently miss committed WAL data.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as actual:
        actual.execute("PRAGMA query_only=ON")
        actual.execute("BEGIN")
        row = actual.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
        if row is None or row[0] != str(SCHEMA_VERSION):
            raise PreflightError(
                "SQLite schema version mismatch; automatic migration is prohibited"
            )
        with closing(sqlite3.connect(":memory:")) as expected:
            for ddl in SCHEMA_DDL:
                expected.execute(ddl)
            for kind, name in expected.execute(
                "SELECT type,name FROM sqlite_master WHERE type IN ('table','index') "
                "AND name NOT LIKE 'sqlite_%'"
            ):
                if not actual.execute(
                    "SELECT 1 FROM sqlite_master WHERE type=? AND name=?", (kind, name)
                ).fetchone():
                    raise PreflightError("SQLite schema is incomplete; startup was blocked")
                if kind == "table":
                    wanted = {col[1] for col in expected.execute(f'PRAGMA table_info("{name}")')}
                    present = {col[1] for col in actual.execute(f'PRAGMA table_info("{name}")')}
                    if not wanted <= present:
                        raise PreflightError("SQLite columns are incomplete; startup was blocked")
        if actual.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' LIMIT 1").fetchone():
            raise PreflightError("Unexpected database triggers; manual review required")
        for sql in COLUMN_BACKFILLS:
            match = re.fullmatch(r"UPDATE (\w+) SET .+? WHERE (.+)", sql)
            if match is None:
                raise PreflightError("Unknown backfill definition; manual review required")
            if actual.execute(f"SELECT 1 FROM {match[1]} WHERE {match[2]} LIMIT 1").fetchone():
                raise PreflightError("Pending backfill detected; startup was blocked")
        actual.rollback()
    return {
        "schema_version": SCHEMA_VERSION,
        "pending_migrations": False,
        "pending_backfills": False,
    }


def main() -> None:
    settings = get_settings()
    if settings.stock_provider != "sqlite":
        raise PreflightError(
            "Desktop requires STOCK_PROVIDER=sqlite; demo/network fallback is prohibited"
        )
    if settings.analysis_port != 8000:
        raise PreflightError("Desktop prototype requires Analysis port 8000")
    # Match the existing default_database_path() exactly, without its mkdir side effect.
    # Its current parents[5] points above the checkout; do not "correct" it here.
    root = Path(storage_connection.__file__).resolve().parents[5]
    configured = settings.sqlite_path or os.environ.get("INVESTBOX_DB_PATH", "").strip()
    path = (
        Path(configured).expanduser().resolve()
        if configured
        else root / storage_connection.DEFAULT_DB_RELATIVE_PATH
    )
    print(json.dumps({"provider": "sqlite", "database_path": str(path), **inspect_database(path)}))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # No Settings/ValidationError dump (it can include secrets).
        print(
            json.dumps(
                {"error": str(error) if isinstance(error, PreflightError) else type(error).__name__}
            )
        )
        sys.exit(1)
