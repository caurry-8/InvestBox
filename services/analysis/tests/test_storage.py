"""SQLite 存储层单元测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.storage import (
    DailyBasicRepository,
    DailyQuoteRepository,
    Database,
    FinancialRepository,
    StockTableRepository,
    SyncRecordRepository,
    SyncStateRepository,
    TechnicalRepository,
    ValuationRepository,
)
from app.storage.schema import SCHEMA_VERSION


@pytest.fixture
def db(tmp_path: Path) -> Database:
    """每个测试一个独立 SQLite 文件，互不污染。"""
    database = Database(tmp_path / "test.db")
    database.initialize()
    return database


class TestSchemaInit:
    def test_initialize_is_idempotent(self, tmp_path: Path) -> None:
        database = Database(tmp_path / "test.db")
        database.initialize()
        # 第二次 initialize 不应该报错
        database.initialize()
        with database.connect() as conn:
            row = conn.query_one("SELECT value FROM schema_meta WHERE key='schema_version'")
        assert row is not None
        assert row["value"] == str(SCHEMA_VERSION)

    def test_initialize_creates_all_tables(self, db: Database) -> None:
        with db.connect() as conn:
            tables = conn.query_all(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
        names = {t["name"] for t in tables}
        assert {
            "stocks",
            "daily_quotes",
            "daily_basic",
            "financial_metrics",
            "valuation_metrics",
            "technical_metrics",
            "sync_state",
            "sync_records",
            "schema_meta",
        }.issubset(names)


class TestStockTableRepository:
    def test_upsert_inserts_rows(self, db: Database) -> None:
        with db.connect() as conn:
            repo = StockTableRepository(conn)
            n = repo.upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "symbol": "600519",
                        "name": "贵州茅台",
                        "exchange": "SSE",
                        "market": "CN",
                        "list_status": "L",
                    },
                    {
                        "ts_code": "000001.SZ",
                        "symbol": "000001",
                        "name": "平安银行",
                        "exchange": "SZSE",
                        "market": "CN",
                        "list_status": "L",
                    },
                ]
            )
        assert n == 2
        assert db_count(db, StockTableRepository) == 2

    def test_upsert_is_idempotent_on_pk(self, db: Database) -> None:
        with db.connect() as conn:
            repo = StockTableRepository(conn)
            repo.upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "symbol": "600519",
                        "name": "贵州茅台",
                        "exchange": "SSE",
                        "market": "CN",
                        "list_status": "L",
                    }
                ]
            )
            # 同一 ts_code 重写
            repo.upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "symbol": "600519",
                        "name": "贵州茅台（改名）",
                        "exchange": "SSE",
                        "market": "CN",
                        "list_status": "L",
                    }
                ]
            )
        assert db_count(db, StockTableRepository) == 1
        with db.connect() as conn:
            rows = StockTableRepository(conn).list_all()
        assert rows[0]["name"] == "贵州茅台（改名）"

    def test_upsert_skips_invalid_rows(self, db: Database) -> None:
        with db.connect() as conn:
            n = StockTableRepository(conn).upsert(
                [
                    {
                        "ts_code": "X",
                        "symbol": "",
                        "name": "",
                        "exchange": "SSE",
                        "market": "CN",
                        "list_status": "L",
                    },  # 全空
                    {
                        "ts_code": "600519.SH",
                        "symbol": "600519",
                        "name": "OK",
                        "exchange": "SSE",
                        "market": "CN",
                        "list_status": "L",
                    },
                ]
            )
        assert n == 1  # 只剩合法的那一行


class TestDailyQuoteRepository:
    def test_upsert_and_latest(self, db: Database) -> None:
        with db.connect() as conn:
            repo = DailyQuoteRepository(conn)
            repo.upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": "2026-09-18",
                        "open": 100,
                        "high": 110,
                        "low": 95,
                        "close": 105,
                        "volume": 1000,
                    },
                    {
                        "ts_code": "600519.SH",
                        "trade_date": "2026-09-19",
                        "open": 101,
                        "high": 111,
                        "low": 96,
                        "close": 106,
                        "volume": 1100,
                    },
                ]
            )
            assert repo.latest_trade_date() == "2026-09-19"
            assert repo.latest_trade_date("600519.SH") == "2026-09-19"
            assert repo.latest_trade_date("000001.SZ") is None

    def test_list_for_symbol_with_window(self, db: Database) -> None:
        with db.connect() as conn:
            DailyQuoteRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": d,
                        "open": 1,
                        "high": 2,
                        "low": 1,
                        "close": 1,
                        "volume": 1,
                    }
                    for d in ("2026-09-15", "2026-09-16", "2026-09-17", "2026-09-18")
                ]
            )
            rows = DailyQuoteRepository(conn).list_for_symbol(
                "600519.SH", start_date="2026-09-16", end_date="2026-09-17"
            )
        assert [r["trade_date"] for r in rows] == ["2026-09-16", "2026-09-17"]


class TestDailyBasicRepository:
    def test_upsert_all_fields(self, db: Database) -> None:
        with db.connect() as conn:
            DailyBasicRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": "2026-09-18",
                        "close": 100.0,
                        "turnover_rate": 1.2,
                        "volume_ratio": 1.5,
                        "pe": 30.0,
                        "pb": 8.0,
                        "total_mv": 1.2e12,
                    }
                ]
            )
            rows = DailyBasicRepository(conn).list_for_symbol("600519.SH")
        assert rows[0]["turnover_rate"] == 1.2
        assert rows[0]["pe"] == 30.0
        assert rows[0]["total_mv"] == 1.2e12


class TestFinancialRepository:
    def test_upsert_with_ann_and_period(self, db: Database) -> None:
        with db.connect() as conn:
            FinancialRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "ann_date": "2026-08-30",
                        "report_period": "2026-06-30",
                        "revenue": 500.0,
                        "net_profit": 200.0,
                        "roe": 18.5,
                    }
                ]
            )
            latest = FinancialRepository(conn).latest_for_symbol("600519.SH")
        assert latest is not None
        assert latest["report_period"] == "2026-06-30"

    def test_latest_picks_max_period(self, db: Database) -> None:
        with db.connect() as conn:
            FinancialRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "ann_date": "2025-04-30",
                        "report_period": "2024-12-31",
                        "revenue": 1.0,
                    },
                    {
                        "ts_code": "600519.SH",
                        "ann_date": "2026-08-30",
                        "report_period": "2026-06-30",
                        "revenue": 2.0,
                    },
                ]
            )
            latest = FinancialRepository(conn).latest_for_symbol("600519.SH")
        assert latest is not None
        assert latest["report_period"] == "2026-06-30"


class TestValuationRepository:
    def test_latest_for_symbol(self, db: Database) -> None:
        with db.connect() as conn:
            ValuationRepository(conn).upsert(
                [
                    {"ts_code": "600519.SH", "trade_date": "2026-09-17", "pe": 29.0},
                    {"ts_code": "600519.SH", "trade_date": "2026-09-18", "pe": 30.0},
                ]
            )
            latest = ValuationRepository(conn).latest_for_symbol("600519.SH")
        assert latest is not None
        assert latest["trade_date"] == "2026-09-18"
        assert latest["pe"] == 30.0


class TestTechnicalRepository:
    def test_upsert_with_indicators(self, db: Database) -> None:
        with db.connect() as conn:
            TechnicalRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": "2026-09-18",
                        "ma20": 100.0,
                        "ma60": 95.0,
                        "ma20_trend": "rising",
                        "macd_dif": 0.5,
                        "macd_dea": 0.3,
                        "rsi": 60.0,
                        "bar_count": 120,
                    }
                ]
            )
            latest = TechnicalRepository(conn).latest_for_symbol("600519.SH")
        assert latest is not None
        assert latest["ma20"] == 100.0
        assert latest["ma20_trend"] == "rising"


class TestSyncStateRepository:
    def test_upsert_and_list(self, db: Database) -> None:
        with db.connect() as conn:
            SyncStateRepository(conn).upsert(
                [
                    {
                        "data_type": "universe",
                        "sync_status": "success",
                        "latest_trade_date": "2026-09-18",
                        "records_synced": 5000,
                    },
                    {
                        "data_type": "daily_quote",
                        "sync_status": "success",
                        "latest_trade_date": "2026-09-18",
                        "records_synced": 5000,
                    },
                ]
            )
            states = SyncStateRepository(conn).list_all()
        assert {s.data_type for s in states} == {"universe", "daily_quote"}

    def test_invalid_status_rejected(self, db: Database) -> None:
        with db.connect() as conn, pytest.raises(ValueError):
            SyncStateRepository(conn).upsert([{"data_type": "universe", "sync_status": "weird"}])


class TestSyncRecordRepository:
    def test_start_and_finish(self, db: Database) -> None:
        with db.connect() as conn:
            repo = SyncRecordRepository(conn)
            rid = repo.start("universe", source="tushare")
            repo.finish(rid, status="success", records_count=100)
            recent = repo.list_recent(5)
        assert len(recent) == 1
        assert recent[0].status == "success"
        assert recent[0].records_count == 100

    def test_finish_with_metadata(self, db: Database) -> None:
        with db.connect() as conn:
            repo = SyncRecordRepository(conn)
            rid = repo.start("universe", metadata={"phase": "bootstrap"})
            repo.finish(
                rid,
                status="success",
                records_count=10,
                metadata={"phase": "incremental"},
            )
            recent = repo.list_recent(1)
        assert recent[0].metadata is not None
        assert recent[0].metadata["phase"] == "incremental"  # 后写覆盖先写

    def test_finish_invalid_status_rejected(self, db: Database) -> None:
        with db.connect() as conn:
            repo = SyncRecordRepository(conn)
            rid = repo.start("universe")
            with pytest.raises(ValueError):
                repo.finish(rid, status="weird", records_count=0)


# ---------------------------------------------------------------- helpers


def db_count(database: Database, repo_cls: type) -> int:
    """取某张表的当前行数（不直接绑 Repository 类名 → 表名）。"""
    table = _TABLE_BY_REPO.get(repo_cls)
    if table is None:
        raise RuntimeError(f"unknown repo: {repo_cls}")
    with database.connect() as conn:
        row = conn.query_one(f"SELECT COUNT(*) AS n FROM {table}")
    return int(row["n"]) if row else 0


_TABLE_BY_REPO = {
    StockTableRepository: "stocks",
    DailyQuoteRepository: "daily_quotes",
    DailyBasicRepository: "daily_basic",
    FinancialRepository: "financial_metrics",
    ValuationRepository: "valuation_metrics",
    TechnicalRepository: "technical_metrics",
}
