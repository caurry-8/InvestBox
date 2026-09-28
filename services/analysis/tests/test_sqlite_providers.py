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
from app.domain.market import MarketMetrics
from app.storage import (
    DailyBasicRepository,
    DailyQuoteRepository,
    Database,
    FinancialRepository,
    StockTableRepository,
    ValuationRepository,
)
from tests.fakes import MappingMarketProvider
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


class TestSqliteQuoteProviderBatch:
    """批量取行情必须与逐只调用**逐位等价**（含键集合、顺序、`days` 窗口）。

    真实库实测：沪深 5222 只标的逐只各开一个连接 16.6s，一个连接跑完 1.0s。
    批量不能顺手改变任何结果语义，否则「性能修复」会变成「口径变更」。
    """

    @staticmethod
    def _seed(db: Database, ts_code: str, dates: tuple[str, ...]) -> None:
        with db.connect() as conn:
            _seed_stock(conn, ts_code)
            DailyQuoteRepository(conn).upsert(
                [
                    {
                        "ts_code": ts_code,
                        "trade_date": d,
                        "open": 100.0,
                        "high": 110.0,
                        "low": 95.0,
                        "close": 105.0,
                        "volume": 1000.0,
                    }
                    for d in dates
                ]
            )

    def test_batch_equals_per_symbol_calls(self, db: Database) -> None:
        symbol_dates = {
            "600519": ("2026-09-15", "2026-09-16", "2026-09-17"),
            "600036": ("2026-09-16", "2026-09-17", "2026-09-18", "2026-09-21"),
            "000858": ("2026-09-17", "2026-09-18"),
        }
        for symbol, dates in symbol_dates.items():
            suffix = "SH" if symbol.startswith("6") else "SZ"
            self._seed(db, f"{symbol}.{suffix}", dates)

        provider = SqliteQuoteProvider(db)
        symbols = list(symbol_dates)
        batch = run_async(provider.fetch_daily_quotes_many(symbols, days=3))
        single = {
            symbol: run_async(provider.fetch_daily_quotes(symbol, days=3)) for symbol in symbols
        }

        assert batch == single
        assert set(batch) == set(symbols)
        assert [q.trade_date for q in batch["000858"]] == [date(2026, 9, 17), date(2026, 9, 18)]

    def test_missing_symbol_gets_an_empty_list(self, db: Database) -> None:
        """没有数据的标的：键仍在，值为空列表（与逐只调用的缺失语义一致）。"""
        self._seed(db, "600519.SH", ("2026-09-17",))

        provider = SqliteQuoteProvider(db)
        batch = run_async(provider.fetch_daily_quotes_many(["600519", "000001"]))

        assert batch["600519"]
        assert batch["000001"] == []

    def test_same_code_written_two_ways_is_not_duplicated(self, db: Database) -> None:
        """`600519` 与 `600519.SH` 会归一化成同一个 ts_code，两边都要拿到数据。"""
        self._seed(db, "600519.SH", ("2026-09-16", "2026-09-17"))

        provider = SqliteQuoteProvider(db)
        batch = run_async(provider.fetch_daily_quotes_many(["600519", "600519.SH"]))

        assert len(batch["600519"]) == 2
        assert len(batch["600519.SH"]) == 2
        assert batch["600519"] == batch["600519.SH"]

    def test_days_zero_window_is_empty_for_every_symbol(self, db: Database) -> None:
        """`days=0` 必须返回空列表（不能退化成「取全部」）—— 两条路径一致。"""
        self._seed(db, "600519.SH", ("2026-09-16", "2026-09-17"))

        provider = SqliteQuoteProvider(db)
        batch = run_async(provider.fetch_daily_quotes_many(["600519"], days=0))

        assert batch["600519"] == []

    def test_batch_marks_the_source_as_connected(self, db: Database) -> None:
        """批量成功也要把「已连通」标出来，否则 /data/status 会一直说未连接。"""
        self._seed(db, "600519.SH", ("2026-09-17",))

        provider = SqliteQuoteProvider(db)
        assert provider.describe().is_live is False
        run_async(provider.fetch_daily_quotes_many(["600519"]))
        assert provider.describe().is_live is True

    def test_default_batch_implementation_loops_single_calls(self) -> None:
        """基类默认实现就是逐只循环 —— HTTP 类数据源不用改一行。"""
        from app.datasource.quote_provider import QuoteProvider

        calls: list[str] = []

        class Counting(QuoteProvider):
            name = "counting"

            async def fetch_daily_quotes(self, symbol: str, **_kwargs: object):  # type: ignore[override]
                calls.append(symbol)
                return []

            def describe(self):  # type: ignore[override]
                raise NotImplementedError

        provider = Counting()
        result = run_async(provider.fetch_daily_quotes_many(["600519", "000858"]))

        assert calls == ["600519", "000858"]
        assert result == {"600519": [], "000858": []}


class TestQuoteBatchConstructionIsEquivalent:
    """批量路径里「行 → 对象」那一步的**逐位等价**（MA20 性能优化的一部分）。

    全市场一次要构造几十万个 `DailyQuote`，所以批量路径绕开了
    `dict` / `sqlite3.Row` 包装，改成**按列位置取值**、并从尾部往前构造
    （落在 `days` 窗口外的行根本不构造）。这是纯性能改动，
    结果必须与「先全量构造再截尾」一字不差 —— 这里把这条性质钉死。
    """

    @staticmethod
    def _seed_rows(db: Database, ts_code: str, dates: tuple[str, ...]) -> None:
        with db.connect() as conn:
            _seed_stock(conn, ts_code)
            DailyQuoteRepository(conn).upsert(
                [
                    {
                        "ts_code": ts_code,
                        "trade_date": d,
                        "open": 100.0 + index,
                        "high": 110.0 + index,
                        "low": 95.0 + index,
                        "close": 105.0 + index,
                        "volume": 1000.0 + index,
                        "amount": 900.0 + index,
                        "pre_close": 99.0 + index,
                    }
                    for index, d in enumerate(dates)
                ]
            )

    @staticmethod
    def _date_series(count: int, *, start_day: int = 1) -> tuple[str, ...]:
        return tuple(f"2026-08-{day:02d}" for day in range(start_day, start_day + count))

    def test_positional_construction_matches_dict_construction(self, db: Database) -> None:
        from app.datasource.quote_provider import apply_days_window
        from app.datasource.sqlite.quote_provider import _to_quotes, _to_quotes_for_symbol

        self._seed_rows(db, "600519.SH", self._date_series(30))

        with db.connect() as conn:
            repository = DailyQuoteRepository(conn)
            dict_rows = repository.list_for_symbol("600519.SH")
            tuple_rows = repository.list_rows_for_symbol("600519.SH")

        for days in (None, 1, 2, 7, 30, 60):
            expected = apply_days_window(_to_quotes(dict_rows), days)
            actual = _to_quotes_for_symbol("600519.SH", tuple_rows, days)
            assert actual == expected, days

    def test_days_zero_is_empty_and_days_none_is_unbounded(self, db: Database) -> None:
        from app.datasource.sqlite.quote_provider import _to_quotes_for_symbol

        self._seed_rows(db, "600519.SH", self._date_series(5))

        with db.connect() as conn:
            tuple_rows = DailyQuoteRepository(conn).list_rows_for_symbol("600519.SH")

        assert _to_quotes_for_symbol("600519.SH", tuple_rows, 0) == []
        assert _to_quotes_for_symbol("600519.SH", tuple_rows, -3) == []
        assert len(_to_quotes_for_symbol("600519.SH", tuple_rows, None)) == 5

    def test_unparseable_rows_are_dropped_by_both_paths(self, db: Database) -> None:
        """无法解析的行（收盘价越界）必须**同样**被丢弃，且不影响 `days` 计数。

        这是尾部反序构造最容易出错的地方：丢弃一行之后要继续往前取，
        而不是把窗口算少一格。
        """
        from app.datasource.quote_provider import apply_days_window
        from app.datasource.sqlite.quote_provider import _to_quotes, _to_quotes_for_symbol

        self._seed_rows(db, "600519.SH", self._date_series(6))
        # 直接把一行的收盘价改成越界值，绕过 DailyQuote 的构造校验
        with db.connect() as conn:
            conn.execute(
                "UPDATE daily_quotes SET close = 1.0, low = 999.0 "
                "WHERE ts_code = '600519.SH' AND trade_date = '2026-08-03'"
            )

        with db.connect() as conn:
            repository = DailyQuoteRepository(conn)
            dict_rows = repository.list_for_symbol("600519.SH")
            tuple_rows = repository.list_rows_for_symbol("600519.SH")

        for days in (None, 2, 4, 5):
            expected = apply_days_window(_to_quotes(dict_rows), days)
            actual = _to_quotes_for_symbol("600519.SH", tuple_rows, days)
            assert actual == expected, days
        # 确认确实丢了一行，否则这个测试什么也没验证
        assert len(_to_quotes(dict_rows)) == 5

    def test_row_tuple_reader_does_not_leak_row_factory(self, db: Database) -> None:
        """`query_all_tuples` 只在**游标**上关掉 `row_factory`，不能影响连接。"""
        self._seed_rows(db, "600519.SH", self._date_series(3))

        with db.connect() as conn:
            tuples = conn.query_all_tuples(
                "SELECT ts_code, trade_date FROM daily_quotes WHERE ts_code = ?",
                ("600519.SH",),
            )
            assert all(isinstance(row, tuple) for row in tuples)
            assert tuples[0][0] == "600519.SH"

            # 同一个连接上的后续查询仍是 Row（可按列名取值）
            row = conn.query_one("SELECT COUNT(*) AS n FROM daily_quotes")
            assert row is not None
            assert row["n"] == 3

            # Repository 的字典路径也仍然正常
            assert len(DailyQuoteRepository(conn).list_for_symbol("600519.SH")) == 3

    def test_raw_tuple_read_matches_dict_read(self, db: Database) -> None:
        """两种读取给出的行内容一致（列顺序是 `_QUOTE_COLUMNS` 的对外契约）。"""
        from app.storage.repository import _QUOTE_COLUMNS

        self._seed_rows(db, "600519.SH", self._date_series(4))

        with db.connect() as conn:
            repository = DailyQuoteRepository(conn)
            dict_rows = repository.list_for_symbol("600519.SH")
            tuple_rows = repository.list_rows_for_symbol("600519.SH")

        # SQL 的列清单就是 _QUOTE_COLUMNS，字典路径按同一顺序打包
        assert list(dict_rows[0]) == list(_QUOTE_COLUMNS)
        assert [tuple(row.values()) for row in dict_rows] == [tuple(row) for row in tuple_rows]

    def test_batch_construction_keeps_symbol_from_the_requested_ts_code(self, db: Database) -> None:
        """`symbol` 取自查询用的 ts_code，与字典路径「从行里取 ts_code」等价。"""
        from app.datasource.sqlite.quote_provider import _to_quotes_for_symbol

        self._seed_rows(db, "000001.SZ", self._date_series(3))

        with db.connect() as conn:
            tuple_rows = DailyQuoteRepository(conn).list_rows_for_symbol("000001.SZ")

        quotes = _to_quotes_for_symbol("000001.SZ", tuple_rows, None)

        assert {quote.symbol for quote in quotes} == {"000001"}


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
    """当日行情指标**严格按项目数据契约**取数。

    | 字段 | 来源表 |
    | --- | --- |
    | `change_pct` | `daily_quotes.pct_chg`（来自 Tushare `daily`） |
    | `turnover_rate` | `daily_basic.turnover_rate` |
    | `volume_ratio` | `daily_basic.volume_ratio` |

    早期实现三个字段全从 `daily_basic` 取，而本库里 `daily_basic.pct_chg`
    恒为 NULL —— 于是涨跌幅永远缺失、`change_pct > 3` 永远筛不出东西。
    下面第一个用例就是这条回归。
    """

    def test_change_pct_comes_from_daily_quotes_not_daily_basic(self, db: Database) -> None:
        """**回归**：涨跌幅必须来自 `daily_quotes.pct_chg`。

        刻意让 `daily_basic.pct_chg` 与 `daily_quotes.pct_chg` 取**不同**的值，
        这样「从哪张表读」是可以被证伪的。
        """
        with db.connect() as conn:
            _seed_stock(conn)
            DailyBasicRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": "2026-09-24",
                        "pct_chg": -99.0,  # 陷阱：不应该被读到
                        "turnover_rate": 1.5,
                        "volume_ratio": 1.2,
                    }
                ]
            )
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

        m = run_async(SqliteMarketProvider(db).fetch_market_metrics("600519"))

        assert m is not None
        assert m.trade_date == date(2026, 9, 24)
        assert m.change_pct == pytest.approx(5.0)
        # 换手率 / 量比仍来自 daily_basic
        assert m.turnover_rate == pytest.approx(1.5)
        assert m.volume_ratio == pytest.approx(1.2)

    def test_change_pct_is_none_when_daily_quotes_has_no_pct_chg(self, db: Database) -> None:
        """`daily_quotes.pct_chg` 缺失（历史行）时保持 None —— 不编造、不取 daily_basic。"""
        with db.connect() as conn:
            _seed_stock(conn)
            DailyBasicRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": "2026-09-24",
                        "pct_chg": 5.0,  # 有值也不该被当成涨跌幅来源
                        "turnover_rate": 1.0,
                        "volume_ratio": 1.0,
                    }
                ]
            )
            DailyQuoteRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": "2026-09-24",
                        "open": 100.0,
                        "high": 110.0,
                        "low": 95.0,
                        "close": 105.0,
                        "volume": 1000.0,
                    }  # 无 pct_chg
                ]
            )

        m = run_async(SqliteMarketProvider(db).fetch_market_metrics("600519"))

        assert m is not None
        assert m.change_pct is None
        assert m.turnover_rate == pytest.approx(1.0)

    def test_fields_must_share_one_trade_date(self, db: Database) -> None:
        """两个表的日期不一致时：取较新的日期，落后一侧的字段保持 None。"""
        with db.connect() as conn:
            _seed_stock(conn)
            DailyBasicRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": "2026-09-23",  # 落后一天
                        "turnover_rate": 1.5,
                        "volume_ratio": 1.2,
                    }
                ]
            )
            DailyQuoteRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": "2026-09-24",
                        "open": 100.0,
                        "high": 110.0,
                        "low": 95.0,
                        "close": 105.0,
                        "volume": 1000.0,
                        "pct_chg": 5.0,
                    }
                ]
            )

        m = run_async(SqliteMarketProvider(db).fetch_market_metrics("600519"))

        assert m is not None
        assert m.trade_date == date(2026, 9, 24)
        assert m.change_pct == pytest.approx(5.0)
        assert m.turnover_rate is None
        assert m.volume_ratio is None

    def test_batch_equals_per_symbol_calls(self, db: Database) -> None:
        """批量取数必须与逐只调用**逐位等价**。"""
        symbols = ["600519", "600036", "000858"]
        ts_codes = ["600519.SH", "600036.SH", "000858.SZ"]
        with db.connect() as conn:
            for ts_code in ts_codes:
                _seed_stock(conn, ts_code)
            DailyBasicRepository(conn).upsert(
                [
                    {
                        "ts_code": ts_code,
                        "trade_date": "2026-09-24",
                        "turnover_rate": 1.0 + index,
                        "volume_ratio": 0.5 + index,
                    }
                    for index, ts_code in enumerate(ts_codes)
                ]
            )
            DailyQuoteRepository(conn).upsert(
                [
                    {
                        "ts_code": ts_code,
                        "trade_date": "2026-09-24",
                        "open": 1.0,
                        "high": 1.0,
                        "low": 1.0,
                        "close": 1.0,
                        "volume": 1.0,
                        "pct_chg": 4.0 + index,
                    }
                    for index, ts_code in enumerate(ts_codes)
                ]
            )

        provider = SqliteMarketProvider(db)
        batch = run_async(provider.fetch_market_metrics_many(symbols))
        single = {symbol: run_async(provider.fetch_market_metrics(symbol)) for symbol in symbols}

        assert batch == single
        assert set(batch) == set(symbols)
        assert batch["000858"] is not None
        assert batch["000858"].change_pct == pytest.approx(6.0)

    def test_batch_returns_none_for_unknown_symbols(self, db: Database) -> None:
        """没有记录的标的：键仍在，值为 None（与逐只调用的缺失语义一致）。"""
        with db.connect() as conn:
            _seed_stock(conn)

        provider = SqliteMarketProvider(db)
        result = run_async(provider.fetch_market_metrics_many(["600519", "000001"]))

        assert result == {"600519": None, "000001": None}
        assert run_async(provider.fetch_market_metrics("600519")) is None

    def test_default_batch_implementation_loops_single_calls(self) -> None:
        """基类默认的批量实现就是逐只循环 —— 未覆写的数据源行为不变。"""
        metrics = MarketMetrics(symbol="600519", trade_date=date(2026, 9, 24), change_pct=1.0)
        provider = MappingMarketProvider({"600519": metrics})

        result = run_async(provider.fetch_market_metrics_many(["600519", "000001"]))

        assert result == {"600519": metrics, "000001": None}
        assert provider.calls == ["600519", "000001"]
