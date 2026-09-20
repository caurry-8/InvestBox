"""日线行情领域模型与 Provider 公共逻辑测试。

覆盖：`DailyQuote` 的价格一致性校验、日期解析、时间窗裁剪、
以及「代码 → ts_code」的解析。这些是所有行情数据源共用的底层约定，
一旦出错会以「数据看起来对但算错了」的形式扩散到后续指标计算，
因此逐条钉住。
"""

from __future__ import annotations

from datetime import date

import pytest

from app.datasource.quote_provider import (
    QuoteRequestError,
    apply_days_window,
    to_ts_code,
)
from app.domain.quote import DailyQuote, parse_compact_date, parse_iso_date


def quote(
    trade_date: str = "2026-09-18",
    *,
    open_: float = 10.0,
    high: float = 11.0,
    low: float = 9.5,
    close: float = 10.5,
    volume: float = 1000.0,
    amount: float | None = None,
    pre_close: float | None = None,
) -> DailyQuote:
    return DailyQuote(
        symbol="600519",
        trade_date=date.fromisoformat(trade_date),
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=volume,
        amount=amount,
        pre_close=pre_close,
    )


class TestDailyQuoteValidation:
    """`DailyQuote` 构造期就要拦住自相矛盾的 K 线。"""

    def test_accepts_consistent_ohlc(self) -> None:
        item = quote(open_=10.0, high=11.0, low=9.5, close=10.5)
        assert item.close == 10.5

    def test_rejects_empty_symbol(self) -> None:
        with pytest.raises(ValueError, match="symbol"):
            DailyQuote(
                symbol="",
                trade_date=date(2026, 9, 18),
                open=10.0,
                high=11.0,
                low=9.5,
                close=10.5,
                volume=100.0,
            )

    def test_rejects_negative_volume(self) -> None:
        with pytest.raises(ValueError, match="成交量"):
            quote(volume=-1.0)

    def test_rejects_non_positive_high(self) -> None:
        with pytest.raises(ValueError, match="最高价"):
            DailyQuote(
                symbol="600519",
                trade_date=date(2026, 9, 18),
                open=0.0,
                high=0.0,
                low=0.0,
                close=0.0,
                volume=0.0,
            )

    def test_rejects_low_above_high(self) -> None:
        with pytest.raises(ValueError, match="不能高于最高价"):
            quote(open_=10.0, high=9.0, low=10.0, close=10.0)

    def test_rejects_close_outside_range(self) -> None:
        with pytest.raises(ValueError, match="收盘价"):
            quote(open_=10.0, high=11.0, low=9.5, close=11.5)

    def test_rejects_open_outside_range(self) -> None:
        with pytest.raises(ValueError, match="开盘价"):
            quote(open_=9.0, high=11.0, low=9.5, close=10.5)

    def test_optional_fields_default_to_none(self) -> None:
        item = quote()
        assert item.amount is None
        assert item.pre_close is None

    def test_to_dict_shape(self) -> None:
        payload = quote(amount=1234.5, pre_close=10.0).to_dict()
        assert payload == {
            "symbol": "600519",
            "trade_date": "2026-09-18",
            "open": 10.0,
            "high": 11.0,
            "low": 9.5,
            "close": 10.5,
            "volume": 1000.0,
            "amount": 1234.5,
            "pre_close": 10.0,
        }


class TestDateParsing:
    """两种日期写法都要能解析，且非法输入一律返回 None（不抛异常）。"""

    def test_iso_date(self) -> None:
        assert parse_iso_date("2026-09-18") == date(2026, 9, 18)
        assert parse_iso_date(" 2026-09-18 ") == date(2026, 9, 18)

    def test_iso_date_accepts_date_object(self) -> None:
        assert parse_iso_date(date(2026, 9, 18)) == date(2026, 9, 18)

    def test_iso_date_rejects_invalid(self) -> None:
        for value in ("20260918", "2026/09/18", "2026-13-01", "", "   ", None, 20260918):
            assert parse_iso_date(value) is None, value

    def test_compact_date(self) -> None:
        assert parse_compact_date("20260918") == date(2026, 9, 18)
        assert parse_compact_date(20260918) == date(2026, 9, 18)

    def test_compact_date_rejects_invalid(self) -> None:
        for value in ("2026-09-18", "2026091", "202609188", "20261301", "", None, True):
            assert parse_compact_date(value) is None, value


class TestDaysWindow:
    """时间窗裁剪。"""

    def test_none_keeps_everything(self) -> None:
        quotes = [quote("2026-09-17"), quote("2026-09-18")]
        assert apply_days_window(quotes, None) == quotes

    def test_keeps_most_recent_n(self) -> None:
        quotes = [quote(f"2026-09-{day:02d}") for day in (15, 16, 17, 18)]
        assert [item.trade_date.day for item in apply_days_window(quotes, 2)] == [17, 18]

    def test_days_larger_than_available_keeps_all(self) -> None:
        quotes = [quote("2026-09-17"), quote("2026-09-18")]
        assert len(apply_days_window(quotes, 99)) == 2

    def test_non_positive_days_returns_empty(self) -> None:
        """`quotes[-0:]` 在 Python 里等于「取全部」，必须显式拦住。"""
        quotes = [quote("2026-09-17"), quote("2026-09-18")]
        assert apply_days_window(quotes, 0) == []
        assert apply_days_window(quotes, -3) == []


class TestToTsCode:
    """代码 → 数据源代码 的解析。"""

    def test_plain_code(self) -> None:
        assert to_ts_code("600519") == "600519.SH"
        assert to_ts_code("000001") == "000001.SZ"
        assert to_ts_code("300750") == "300750.SZ"
        assert to_ts_code("830799") == "830799.BJ"

    def test_suffixed_forms(self) -> None:
        assert to_ts_code("600519.SH") == "600519.SH"
        assert to_ts_code("sh600519") == "600519.SH"
        assert to_ts_code(" 600519 ") == "600519.SH"

    def test_unknown_code_raises(self) -> None:
        with pytest.raises(QuoteRequestError, match="无法识别"):
            to_ts_code("茅台")

    def test_undeterminable_exchange_raises(self) -> None:
        """5 开头无对应交易所规则时不能猜后缀。"""
        with pytest.raises(QuoteRequestError, match="无法推断"):
            to_ts_code("700000")
