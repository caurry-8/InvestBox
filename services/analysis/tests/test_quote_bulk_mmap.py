"""批量读取的连接级 mmap 只改变 I/O，不能改变行情、窗口或只读权限。"""

from datetime import date, timedelta

import pytest

from app.datasource.sqlite import SqliteQuoteProvider
from app.datasource.sqlite import quote_provider as sqlite_quotes
from app.storage import DailyQuoteRepository, Database
from tests.helpers import run_async


@pytest.fixture
def history_db(tmp_path):
    path = tmp_path / "history.db"
    with Database(path) as database, database.connect() as connection:
        rows = []
        for code in ("000407.SZ", "600519.SH"):
            for offset in range(500):
                close = 10 + offset / 100
                rows.append({
                    "ts_code": code,
                    "trade_date": (date(2024, 1, 1) + timedelta(days=offset)).isoformat(),
                    "open": close, "high": close + 1, "low": close - 1,
                    "close": close, "volume": 1000, "amount": None, "pre_close": None,
                })
        DailyQuoteRepository(connection).upsert(rows)
        # 最近窗口内存在坏行情：必须跳过并继续向前取足有效 K 线。
        connection.execute(
            "UPDATE daily_quotes SET close=999 WHERE ts_code='000407.SZ' "
            "AND trade_date IN ('2025-05-10', '2025-05-12')"
        )
    return Database(path, read_only=True)


@pytest.mark.parametrize("days", [None, -1, 0, 1, 10, 120, 140, 600])
def test_mapping_and_pager_return_identical_valid_quotes(history_db, monkeypatch, days):
    provider = SqliteQuoteProvider(history_db)
    symbols = ["000407", "000407.SZ", "600519", "999999"]
    mapped = run_async(provider.fetch_daily_quotes_many(symbols, days=days))
    monkeypatch.setattr(sqlite_quotes, "_BULK_MMAP_BYTES", 0)
    paged = run_async(provider.fetch_daily_quotes_many(symbols, days=days))
    singles = {symbol: run_async(provider.fetch_daily_quotes(symbol, days=days))
               for symbol in symbols}
    assert mapped == paged == singles
    assert mapped["999999"] == []
    if days is None:
        assert len(mapped["000407"]) == 498
        assert mapped["000407"][0].trade_date == date(2024, 1, 1)
    if days is not None and 0 < days < 498:
        assert len(mapped["000407"]) == days


@pytest.mark.parametrize("days", [None, 10])
def test_date_bounds_and_ascending_order_unchanged(history_db, monkeypatch, days):
    provider = SqliteQuoteProvider(history_db)
    kwargs = {"start_date": date(2024, 2, 1), "end_date": date(2025, 5, 10), "days": days}
    mapped = run_async(provider.fetch_daily_quotes_many(["000407"], **kwargs))
    monkeypatch.setattr(sqlite_quotes, "_BULK_MMAP_BYTES", 0)
    paged = run_async(provider.fetch_daily_quotes_many(["000407"], **kwargs))
    assert mapped == paged
    quotes = mapped["000407"]
    assert [bar.trade_date for bar in quotes] == sorted(bar.trade_date for bar in quotes)
    assert quotes[-1].trade_date == date(2025, 5, 9)
    assert quotes[0].trade_date >= kwargs["start_date"]


def test_mmap_is_scoped_to_one_bulk_connection_and_does_not_write(history_db, monkeypatch):
    history_db.initialize()
    before = history_db.path.read_bytes()
    with history_db.connect() as connection:
        original_mmap = tuple(connection.query_one("PRAGMA mmap_size"))
    original_connect = history_db.connect
    traces = []

    def connect():
        connection = original_connect()
        trace = []
        traces.append(trace)
        connection.raw.set_trace_callback(trace.append)
        return connection

    monkeypatch.setattr(history_db, "connect", connect)
    provider = SqliteQuoteProvider(history_db)
    run_async(provider.fetch_daily_quotes_many(["000407", "000407.SZ", "600519"], days=120))
    assert len(traces) == 1
    assert sum(sql.startswith("PRAGMA mmap_size=") for sql in traces[0]) == 1
    assert sum("FROM daily_quotes" in sql for sql in traces[0]) == 2
    with original_connect() as connection:
        assert tuple(connection.query_one("PRAGMA mmap_size")) == original_mmap
        assert connection.query_one("PRAGMA query_only")[0] == 1
    assert history_db.path.read_bytes() == before


def test_next_request_reads_newly_committed_quotes_without_a_result_cache(history_db):
    provider = SqliteQuoteProvider(history_db)
    before = run_async(provider.fetch_daily_quotes_many(["000407"], days=None))["000407"]
    with Database(history_db.path) as writer, writer.connect() as connection:
        DailyQuoteRepository(connection).upsert([{
            "ts_code": "000407.SZ", "trade_date": "2025-05-15",
            "open": 15, "high": 16, "low": 14, "close": 15, "volume": 1000,
        }])
    after = run_async(provider.fetch_daily_quotes_many(["000407"], days=None))["000407"]
    assert after[:-1] == before
    assert after[-1].trade_date == date(2025, 5, 15)


def test_raw_buffers_released_after_last_alias_without_sharing_result_lists(
    history_db, monkeypatch,
):
    provider = SqliteQuoteProvider(history_db)
    buffers = provider._read_quotes_many(("000407.SZ", "600519.SH"), None, None)
    monkeypatch.setattr(provider, "_read_quotes_many", lambda *args: buffers)
    original_convert = sqlite_quotes._to_quotes_for_symbol
    remaining_keys = []

    def convert(*args):
        remaining_keys.append(set(buffers))
        return original_convert(*args)

    monkeypatch.setattr(sqlite_quotes, "_to_quotes_for_symbol", convert)
    result = run_async(provider.fetch_daily_quotes_many(
        ["000407", "600519", "000407.SZ"], days=120,
    ))
    assert remaining_keys == [
        {"000407.SZ", "600519.SH"}, {"000407.SZ", "600519.SH"}, {"000407.SZ"},
    ]
    assert buffers == {}
    assert result["000407"] == result["000407.SZ"]
    assert result["000407"] is not result["000407.SZ"]
    result["000407"].clear()
    assert len(result["000407.SZ"]) == 120
