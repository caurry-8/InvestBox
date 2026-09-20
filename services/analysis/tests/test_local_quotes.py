"""本地样本日线行情数据源测试。

重点：

1. 随代码提交的样本文件本身要满足**数据契约**（5 只股票 × 30 个交易日、
   字段完整、K 线自洽、只含工作日）。
2. 加载必须**确定性**：同样的输入永远得到同样的结果。
3. 样本文件损坏时必须**明确报错**，而不是静默返回「这几天没行情」。
4. 任何情况下都不能把自己描述成真实行情（`is_live=False` + 警示语）。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from app.datasource.local_quotes import (
    DEFAULT_QUOTES_PATH,
    LOCAL_QUOTE_PROVIDER_NAME,
    LocalSeedQuoteProvider,
)
from app.datasource.quote_provider import QuoteRequestError
from tests.helpers import run_async

#: 样本文件里必须出现的行情字段
EXPECTED_FIELDS = {
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "pre_close",
}

#: 样本覆盖的股票数量与交易日数量
EXPECTED_STOCKS = 5
EXPECTED_DAYS = 30


def quote_row(trade_date: str = "2026-09-18", **overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "trade_date": trade_date,
        "open": 10.0,
        "high": 11.0,
        "low": 9.5,
        "close": 10.5,
        "volume": 1000,
        "amount": 10000.0,
        "pre_close": 10.0,
    }
    row.update(overrides)
    return row


def stock_entry(
    symbol: str = "600519",
    *,
    exchange: str = "SSE",
    name: str = "贵州茅台",
    quotes: list[object] | None = None,
) -> dict[str, object]:
    return {
        "symbol": symbol,
        "exchange": exchange,
        "name": name,
        "quotes": [quote_row()] if quotes is None else quotes,
    }


def write_seed(tmp_dir: Path, stocks: list[object]) -> Path:
    """写一个自造的样本行情文件，用于覆盖各种损坏场景。"""
    path = tmp_dir / "quotes.json"
    payload = {
        "_meta": {"kind": "mock", "is_live": False, "warning": "这是测试用的样本行情警示语"},
        "stocks": stocks,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def load(provider: LocalSeedQuoteProvider, symbol: str, **kwargs: object) -> list:
    return run_async(provider.fetch_daily_quotes(symbol, **kwargs))  # type: ignore[arg-type]


class TestShippedSeedFile:
    """随代码提交的样本文件本身。"""

    def test_meta_is_marked_as_mock(self) -> None:
        payload = json.loads(DEFAULT_QUOTES_PATH.read_text(encoding="utf-8"))
        meta = payload["_meta"]

        assert meta["kind"] == "mock"
        assert meta["is_live"] is False
        assert meta["provider"] == LOCAL_QUOTE_PROVIDER_NAME
        # 警示语必须说明「不是真实行情」
        assert "不是真实行情" in meta["warning"]

    def test_covers_five_stocks_with_thirty_trading_days(self) -> None:
        payload = json.loads(DEFAULT_QUOTES_PATH.read_text(encoding="utf-8"))
        stocks = payload["stocks"]

        assert len(stocks) == EXPECTED_STOCKS
        for item in stocks:
            assert len(item["quotes"]) == EXPECTED_DAYS, item["symbol"]

    def test_every_stock_can_be_fetched(self) -> None:
        payload = json.loads(DEFAULT_QUOTES_PATH.read_text(encoding="utf-8"))
        provider = LocalSeedQuoteProvider()

        for item in payload["stocks"]:
            quotes = load(provider, item["symbol"])
            assert len(quotes) == EXPECTED_DAYS, item["symbol"]
            assert all(quote.symbol == item["symbol"] for quote in quotes)

    def test_all_stocks_share_the_same_trading_days(self) -> None:
        """同一市场同一段窗口，各标的的交易日应当完全一致。"""
        payload = json.loads(DEFAULT_QUOTES_PATH.read_text(encoding="utf-8"))
        provider = LocalSeedQuoteProvider()

        calendars = {
            tuple(quote.trade_date for quote in load(provider, item["symbol"]))
            for item in payload["stocks"]
        }
        assert len(calendars) == 1

    def test_trading_days_are_weekdays_and_ascending(self) -> None:
        quotes = load(LocalSeedQuoteProvider(), "600519")
        days = [quote.trade_date for quote in quotes]

        assert days == sorted(days)
        assert len(set(days)) == len(days)
        # 只排除了周末，不含节假日日历 —— 样本数据的口径要写在明面上
        assert all(day.weekday() < 5 for day in days)

    def test_field_completeness_and_ohlc_consistency(self) -> None:
        payload = json.loads(DEFAULT_QUOTES_PATH.read_text(encoding="utf-8"))

        for item in payload["stocks"]:
            for row in item["quotes"]:
                assert set(row) == EXPECTED_FIELDS, row
                assert row["low"] <= row["open"] <= row["high"], row
                assert row["low"] <= row["close"] <= row["high"], row
                assert row["high"] > 0
                assert row["volume"] >= 0
                assert row["amount"] > 0
                assert row["pre_close"] > 0

    def test_is_not_live_and_says_so(self) -> None:
        provider = LocalSeedQuoteProvider()
        assert provider.is_live is False

        info = provider.describe()
        assert info.provider == LOCAL_QUOTE_PROVIDER_NAME
        assert info.is_live is False
        assert info.message

        # 读取样本文件后，警示语来自文件本身
        load(provider, "600519")
        after = provider.describe()
        assert after.is_live is False
        assert "不是真实行情" in after.message

    def test_values_are_deterministic(self) -> None:
        """同样的文件永远得到同样的结果（两次加载、两个实例都一致）。"""
        first_provider = LocalSeedQuoteProvider()
        second_provider = LocalSeedQuoteProvider()

        first = load(first_provider, "600519")
        assert first == load(first_provider, "600519")
        assert first == load(second_provider, "600519")

        # 锚定首末两条，防止样本文件被无意间重新生成
        assert first[0].trade_date == date(2026, 8, 10)
        assert first[0].open == 1513.26
        assert first[0].close == 1528.54
        assert first[0].volume == 45473.0
        assert first[-1].trade_date == date(2026, 9, 18)

    def test_realistic_units(self) -> None:
        """量纲要合理：成交额（千元）≈ 成交量（手）× 100 股 × 均价。"""
        quotes = load(LocalSeedQuoteProvider(), "600519")

        for quote in quotes:
            average = (quote.open + quote.high + quote.low + quote.close) / 4
            expected = quote.volume * average / 10
            assert quote.amount == pytest.approx(expected, rel=0.02), quote


class TestWindowing:
    """days 与日期区间的组合语义。"""

    def test_no_filter_returns_everything(self) -> None:
        assert len(load(LocalSeedQuoteProvider(), "600519")) == EXPECTED_DAYS

    def test_days_keeps_most_recent(self) -> None:
        quotes = load(LocalSeedQuoteProvider(), "600519", days=5)

        assert len(quotes) == 5
        assert quotes[-1].trade_date == date(2026, 9, 18)

    def test_days_exceeding_available_keeps_all(self) -> None:
        assert len(load(LocalSeedQuoteProvider(), "600519", days=999)) == EXPECTED_DAYS

    def test_date_range_is_inclusive(self) -> None:
        quotes = load(
            LocalSeedQuoteProvider(),
            "600519",
            start_date=date(2026, 8, 10),
            end_date=date(2026, 8, 12),
        )

        assert [quote.trade_date for quote in quotes] == [
            date(2026, 8, 10),
            date(2026, 8, 11),
            date(2026, 8, 12),
        ]

    def test_range_combined_with_days(self) -> None:
        quotes = load(
            LocalSeedQuoteProvider(),
            "600519",
            days=2,
            start_date=date(2026, 8, 10),
        )

        assert len(quotes) == 2
        assert quotes[0].trade_date == date(2026, 9, 17)
        assert quotes[-1].trade_date == date(2026, 9, 18)

    def test_empty_range_returns_empty(self) -> None:
        quotes = load(
            LocalSeedQuoteProvider(),
            "600519",
            start_date=date(2030, 1, 1),
            end_date=date(2030, 12, 31),
        )
        assert quotes == []

    def test_unknown_symbol_returns_empty(self) -> None:
        """样本里没有的标的返回空列表（不是报错，也不是别的股票的数据）。"""
        assert load(LocalSeedQuoteProvider(), "999999") == []
        assert load(LocalSeedQuoteProvider(), "not-a-code") == []

    def test_suffixed_symbol_resolves(self) -> None:
        assert len(load(LocalSeedQuoteProvider(), "600519.SH")) == EXPECTED_DAYS
        assert len(load(LocalSeedQuoteProvider(), "sh600519")) == EXPECTED_DAYS

    def test_wrong_exchange_suffix_returns_empty(self) -> None:
        """后缀与样本不一致时不能静默返回另一只交易所的数据。"""
        assert load(LocalSeedQuoteProvider(), "600519.SZ") == []


class TestBrokenSeedFile:
    """样本文件损坏时必须明确报错。"""

    def test_missing_file_raises(self, tmp_dir: Path) -> None:
        provider = LocalSeedQuoteProvider(tmp_dir / "not-exist.json")

        with pytest.raises(QuoteRequestError, match="不可读"):
            load(provider, "600519")

    def test_broken_json_raises(self, tmp_dir: Path) -> None:
        path = tmp_dir / "broken.json"
        path.write_text("{ not json", encoding="utf-8")

        with pytest.raises(QuoteRequestError, match="不是合法 JSON"):
            load(LocalSeedQuoteProvider(path), "600519")

    def test_top_level_not_object_raises(self, tmp_dir: Path) -> None:
        path = tmp_dir / "list.json"
        path.write_text("[1, 2, 3]", encoding="utf-8")

        with pytest.raises(QuoteRequestError, match="顶层结构必须是对象"):
            load(LocalSeedQuoteProvider(path), "600519")

    def test_missing_stocks_raises(self, tmp_dir: Path) -> None:
        path = tmp_dir / "empty.json"
        path.write_text('{"_meta": {}}', encoding="utf-8")

        with pytest.raises(QuoteRequestError, match="stocks"):
            load(LocalSeedQuoteProvider(path), "600519")

    def test_empty_stocks_raises(self, tmp_dir: Path) -> None:
        with pytest.raises(QuoteRequestError, match="stocks"):
            load(LocalSeedQuoteProvider(write_seed(tmp_dir, [])), "600519")

    def test_stock_entry_not_object_raises(self, tmp_dir: Path) -> None:
        with pytest.raises(QuoteRequestError, match="条目必须是对象"):
            load(LocalSeedQuoteProvider(write_seed(tmp_dir, ["oops"])), "600519")

    def test_illegal_exchange_raises(self, tmp_dir: Path) -> None:
        stocks = [stock_entry(exchange="NOT_AN_EXCHANGE")]

        with pytest.raises(QuoteRequestError, match="交易所非法"):
            load(LocalSeedQuoteProvider(write_seed(tmp_dir, stocks)), "600519")

    def test_missing_symbol_raises(self, tmp_dir: Path) -> None:
        stocks = [{"exchange": "SSE", "quotes": [quote_row()]}]

        with pytest.raises(QuoteRequestError, match="缺少字段"):
            load(LocalSeedQuoteProvider(write_seed(tmp_dir, stocks)), "600519")

    def test_empty_symbol_raises(self, tmp_dir: Path) -> None:
        with pytest.raises(QuoteRequestError, match="symbol 不能为空"):
            load(LocalSeedQuoteProvider(write_seed(tmp_dir, [stock_entry(symbol="")])), "600519")

    def test_missing_quotes_raises(self, tmp_dir: Path) -> None:
        stocks = [{"symbol": "600519", "exchange": "SSE"}]

        with pytest.raises(QuoteRequestError, match="quotes"):
            load(LocalSeedQuoteProvider(write_seed(tmp_dir, stocks)), "600519")

    def test_empty_quotes_raises(self, tmp_dir: Path) -> None:
        stocks = [stock_entry(quotes=[])]

        with pytest.raises(QuoteRequestError, match="quotes"):
            load(LocalSeedQuoteProvider(write_seed(tmp_dir, stocks)), "600519")

    def test_non_numeric_value_raises(self, tmp_dir: Path) -> None:
        stocks = [stock_entry(quotes=[quote_row(close="十块五")])]

        with pytest.raises(QuoteRequestError, match="必须是数值"):
            load(LocalSeedQuoteProvider(write_seed(tmp_dir, stocks)), "600519")

    def test_boolean_value_raises(self, tmp_dir: Path) -> None:
        """JSON 的 true 不能被当成 1 变成价格。"""
        stocks = [stock_entry(quotes=[quote_row(close=True)])]

        with pytest.raises(QuoteRequestError, match="必须是数值"):
            load(LocalSeedQuoteProvider(write_seed(tmp_dir, stocks)), "600519")

    def test_invalid_date_raises(self, tmp_dir: Path) -> None:
        stocks = [stock_entry(quotes=[quote_row("20260918")])]

        with pytest.raises(QuoteRequestError, match="trade_date 非法"):
            load(LocalSeedQuoteProvider(write_seed(tmp_dir, stocks)), "600519")

    def test_inconsistent_ohlc_raises(self, tmp_dir: Path) -> None:
        stocks = [stock_entry(quotes=[quote_row(close=99.0)])]

        with pytest.raises(QuoteRequestError, match="记录非法"):
            load(LocalSeedQuoteProvider(write_seed(tmp_dir, stocks)), "600519")

    def test_unsorted_dates_raise(self, tmp_dir: Path) -> None:
        quotes = [quote_row("2026-09-18"), quote_row("2026-09-17")]
        stocks = [stock_entry(quotes=quotes)]

        with pytest.raises(QuoteRequestError, match="升序"):
            load(LocalSeedQuoteProvider(write_seed(tmp_dir, stocks)), "600519")

    def test_duplicate_dates_raise(self, tmp_dir: Path) -> None:
        quotes = [quote_row("2026-09-18"), quote_row("2026-09-18")]
        stocks = [stock_entry(quotes=quotes)]

        with pytest.raises(QuoteRequestError, match="重复的 trade_date"):
            load(LocalSeedQuoteProvider(write_seed(tmp_dir, stocks)), "600519")

    def test_duplicate_symbol_raises(self, tmp_dir: Path) -> None:
        stocks = [stock_entry(), stock_entry()]

        with pytest.raises(QuoteRequestError, match="重复的 symbol"):
            load(LocalSeedQuoteProvider(write_seed(tmp_dir, stocks)), "600519")
