"""`daily_quotes.pct_chg` 的 schema 迁移（增量、向后兼容、幂等）。

背景：涨跌幅必须来自 `daily`（落地为 `daily_quotes`），而 `daily_basic.pct_chg`
在实际数据里恒为 NULL。加这一列时**不能**重建表、不能清空数据 ——
历史行允许为 NULL（语义是「这一列当时还没采集」），真实库保持原样。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.storage import Database
from app.storage.connection import DatabaseConnection
from app.storage.repository import DailyQuoteRepository
from app.storage.schema import COLUMN_MIGRATIONS


def _legacy_daily_quotes_ddl() -> str:
    """迁移前那一版的 `daily_quotes`（没有 `pct_chg`）。"""
    return """
    CREATE TABLE daily_quotes (
      ts_code     TEXT NOT NULL,
      trade_date  TEXT NOT NULL,
      open        REAL,
      high        REAL,
      low         REAL,
      close       REAL,
      pre_close   REAL,
      volume      REAL,
      amount      REAL,
      updated_at  TEXT NOT NULL,
      PRIMARY KEY (ts_code, trade_date)
    )
    """


@pytest.fixture
def legacy_path(tmp_path: Path) -> Iterator[Path]:
    """造一个「迁移前」的库：只有旧 schema 的 `daily_quotes` + 一行历史数据。"""
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(_legacy_daily_quotes_ddl())
        conn.execute(
            "INSERT INTO daily_quotes("
            "ts_code, trade_date, open, high, low, close, pre_close, volume, amount, updated_at"
            ") VALUES ('600519.SH', '2026-09-24', 1.0, 2.0, 0.5, 1.5, 1.4, 100.0, 1000.0, "
            "'2026-09-24T00:00:00')"
        )
        conn.commit()
    finally:
        conn.close()
    yield path


def _columns(db: Database, table: str) -> set[str]:
    with db.connect() as conn:
        return {str(row["name"]) for row in conn.query_all(f'PRAGMA table_info("{table}")')}


class TestDailyQuotesPctChgMigration:
    def test_column_is_declared_in_the_schema(self) -> None:
        assert ("daily_quotes", "pct_chg", "REAL") in COLUMN_MIGRATIONS

    def test_fresh_database_has_the_column(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "fresh.db")
        db.initialize()
        try:
            assert "pct_chg" in _columns(db, "daily_quotes")
        finally:
            db.close()

    def test_legacy_database_gets_the_column_without_losing_rows(self, legacy_path: Path) -> None:
        """迁移只追加可空列：历史行还在，`pct_chg` 为 NULL。"""
        db = Database(legacy_path)
        db.initialize()
        try:
            assert "pct_chg" in _columns(db, "daily_quotes")
            with db.connect() as conn:
                row = conn.query_one(
                    "SELECT ts_code, close, pct_chg FROM daily_quotes WHERE ts_code = '600519.SH'"
                )
            assert row is not None
            assert row["close"] == 1.5  # 原数据未被动
            assert row["pct_chg"] is None  # 旧行保持 NULL，不是 0
        finally:
            db.close()

    def test_migration_is_idempotent(self, legacy_path: Path) -> None:
        """重复 initialize 不报错、不重复加列。"""
        for _ in range(3):
            db = Database(legacy_path)
            db.initialize()
            try:
                assert "pct_chg" in _columns(db, "daily_quotes")
            finally:
                db.close()

    def test_upsert_round_trips_pct_chg(self, tmp_path: Path) -> None:
        """迁移后写入路径要真的把 `pct_chg` 存下来（读回来一致）。"""
        db = Database(tmp_path / "roundtrip.db")
        db.initialize()
        try:
            with db.connect() as conn:
                DailyQuoteRepository(conn).upsert(
                    [
                        {
                            "ts_code": "600519.SH",
                            "trade_date": "2026-09-24",
                            "open": 100.0,
                            "high": 110.0,
                            "low": 95.0,
                            "close": 105.0,
                            "pre_close": 100.0,
                            "pct_chg": 5.0,
                            "volume": 1000.0,
                        }
                    ]
                )
            with db.connect() as conn:
                row = conn.query_one("SELECT pct_chg FROM daily_quotes WHERE ts_code = '600519.SH'")
            assert row is not None
            assert row["pct_chg"] == pytest.approx(5.0)

            # 幂等：同一天重复 upsert 覆盖，不产生第二行
            with db.connect() as conn:
                DailyQuoteRepository(conn).upsert(
                    [
                        {
                            "ts_code": "600519.SH",
                            "trade_date": "2026-09-24",
                            "pct_chg": 7.5,
                        }
                    ]
                )
                count = conn.query_one(
                    "SELECT COUNT(*) AS n FROM daily_quotes WHERE ts_code = '600519.SH'"
                )
            assert count is not None
            assert count["n"] == 1
            with db.connect() as conn:
                row = conn.query_one("SELECT pct_chg FROM daily_quotes WHERE ts_code = '600519.SH'")
            assert row is not None
            assert row["pct_chg"] == pytest.approx(7.5)
        finally:
            db.close()


class TestColumnMigrationHelper:
    def test_missing_column_is_added_once(self, tmp_path: Path) -> None:
        from app.storage.connection import _migrate_columns

        conn = sqlite3.connect(str(tmp_path / "helper.db"))
        try:
            conn.execute(_legacy_daily_quotes_ddl())
            first = _migrate_columns(conn)
            second = _migrate_columns(conn)
        finally:
            conn.close()

        assert first == ["daily_quotes.pct_chg REAL"]
        assert second == []

    def test_unknown_table_is_skipped(self, tmp_path: Path) -> None:
        """表还不存在时交给 DDL，不在这里硬造。"""
        from app.storage.connection import _migrate_columns

        conn = sqlite3.connect(str(tmp_path / "empty.db"))
        try:
            assert _migrate_columns(conn) == []
        finally:
            conn.close()

    def test_database_connection_type_is_used(self) -> None:
        """`DatabaseConnection` 必须仍然公开 `query_all`（迁移依赖它）。"""
        assert hasattr(DatabaseConnection, "query_all")
