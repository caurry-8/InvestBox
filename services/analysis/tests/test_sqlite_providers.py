"""SQLite-backed Provider 单元测试。

不连真实 Tushare —— 把数据写到 SQLite，然后断言 Provider 的 fetch_* 返回
与已有 LocalSeed* 行为一致（同一接口契约）。
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from app.datasource.sqlite import (
    SqliteFinancialProvider,
    SqliteMarketProvider,
    SqliteQuoteProvider,
    SqliteStockProvider,
    SqliteValuationProvider,
)
from app.storage import (
    DailyBasicRepository,
    DailyQuoteRepository,
    Database,
    FinancialRepository,
    StockTableRepository,
    ValuationRepository,
)
from tests.helpers import run_async


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "test.db")
    database.initialize()
    return database


def _seed_stock(conn, ts_code: str = "600519.SH") -> None:
    StockTableRepository(conn).upsert(
        [
            {
                "ts_code": ts_code,
                "symbol": ts_code.split(".")[0],
                "name": "测试标的",
                "exchange": "SSE",
                "market": "CN",
                "list_status": "L",
            }
        ]
    )


class TestSqliteStockProvider:
    def test_fetch_stocks_from_db(self, db: Database) -> None:
        with db.connect() as conn:
            _seed_stock(conn)

        provider = SqliteStockProvider(db)
        stocks = run_async(provider.fetch_stocks())

        assert len(stocks) == 1
        assert stocks[0].ts_code == "600519.SH"
        assert provider.describe().is_live is True

    def test_fetch_stocks_empty_db_raises(self, db: Database) -> None:
        """本地未同步时必须明确报错，**不**悄悄回落到样本数据。"""
        from app.datasource.base import ProviderRequestError

        provider = SqliteStockProvider(db)
        with pytest.raises(ProviderRequestError):
            run_async(provider.fetch_stocks())


class TestSqliteQuoteProvider:
    def test_fetch_daily_quotes_returns_chronological(self, db: Database) -> None:
        with db.connect() as conn:
            _seed_stock(conn)
            DailyQuoteRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": d,
                        "open": 100.0,
                        "high": 110.0,
                        "low": 95.0,
                        "close": 105.0,
                        "volume": 1000.0,
                    }
                    for d in ("2026-09-15", "2026-09-16", "2026-09-17")
                ]
            )

        provider = SqliteQuoteProvider(db)
        quotes = run_async(provider.fetch_daily_quotes("600519"))

        assert [q.trade_date for q in quotes] == [
            date(2026, 9, 15),
            date(2026, 9, 16),
            date(2026, 9, 17),
        ]
        assert quotes[0].close == 105.0

    def test_fetch_daily_quotes_respects_days_window(self, db: Database) -> None:
        with db.connect() as conn:
            _seed_stock(conn)
            DailyQuoteRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": d,
                        "open": 100.0,
                        "high": 110.0,
                        "low": 95.0,
                        "close": 105.0,
                        "volume": 1000.0,
                    }
                    for d in ("2026-09-15", "2026-09-16", "2026-09-17")
                ]
            )

        provider = SqliteQuoteProvider(db)
        quotes = run_async(provider.fetch_daily_quotes("600519", days=2))

        assert len(quotes) == 2
        assert quotes[-1].trade_date == date(2026, 9, 17)


class TestSqliteFinancialProvider:
    def test_fetch_financials_returns_latest(self, db: Database) -> None:
        with db.connect() as conn:
            _seed_stock(conn)
            FinancialRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "ann_date": "2025-04-30",
                        "report_period": "2024-12-31",
                        "revenue": 100.0,
                        "net_profit": 50.0,
                        "roe": 15.0,
                    },
                    {
                        "ts_code": "600519.SH",
                        "ann_date": "2026-08-30",
                        "report_period": "2026-06-30",
                        "revenue": 200.0,
                        "net_profit": 100.0,
                        "roe": 18.0,
                    },
                ]
            )

        provider = SqliteFinancialProvider(db)
        metrics = run_async(provider.fetch_financials("600519"))

        assert metrics is not None
        assert metrics.report_period == date(2026, 6, 30)
        assert metrics.ann_date == date(2026, 8, 30)
        assert metrics.roe == 18.0

    def test_fetch_financials_returns_none_when_missing(self, db: Database) -> None:
        with db.connect() as conn:
            _seed_stock(conn)
        provider = SqliteFinancialProvider(db)
        assert run_async(provider.fetch_financials("600519")) is None


class TestSqliteValuationProvider:
    def test_fetch_valuations_returns_latest(self, db: Database) -> None:
        with db.connect() as conn:
            _seed_stock(conn)
            ValuationRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": "2026-09-17",
                        "pe": 29.0,
                        "pb": 7.5,
                        "total_mv": 1.0e12,
                    },
                    {
                        "ts_code": "600519.SH",
                        "trade_date": "2026-09-18",
                        "pe": 30.0,
                        "pb": 8.0,
                        "total_mv": 1.1e12,
                    },
                ]
            )

        provider = SqliteValuationProvider(db)
        v = run_async(provider.fetch_valuations("600519"))

        assert v is not None
        assert v.as_of_date == date(2026, 9, 18)
        assert v.pe == 30.0


class TestSqliteMarketProvider:
    def test_fetch_market_metrics(self, db: Database) -> None:
        with db.connect() as conn:
            _seed_stock(conn)
            DailyBasicRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": "2026-09-18",
                        "pct_chg": 5.0,
                        "turnover_rate": 1.5,
                        "volume_ratio": 1.2,
                        "close": 105.0,
                    }
                ]
            )

        provider = SqliteMarketProvider(db)
        m = run_async(provider.fetch_market_metrics("600519"))

        assert m is not None
        assert m.trade_date == date(2026, 9, 18)
        assert m.turnover_rate == 1.5
        assert m.volume_ratio == 1.2
        # change_pct 直接来自 Tushare daily_basic.pct_chg
        assert m.change_pct == pytest.approx(5.0, abs=0.01)

    def test_change_pct_unavailable_when_pct_chg_missing(self, db: Database) -> None:
        """没有 pct_chg 时 change_pct 应保持 None —— 不能编造 0。"""
        with db.connect() as conn:
            _seed_stock(conn)
            DailyBasicRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": "2026-09-18",
                        "turnover_rate": 1.0,
                        "volume_ratio": 1.0,
                        "close": 100.0,
                    }  # 无 pct_chg
                ]
            )

        provider = SqliteMarketProvider(db)
        m = run_async(provider.fetch_market_metrics("600519"))
        assert m is not None
        assert m.change_pct is None
