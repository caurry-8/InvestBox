"""当日行情指标领域模型测试。

这个模型只有一条真正重要的规则：**缺失必须是 `None`，不能变成 0**。

`change_pct = 0` 表示平盘，`change_pct = 缺失` 表示没有数据 ——
在 `change_pct < -1` 下两者结论相同，但在 `change_pct >= 0` 下会得出
**相反**的结果。`volume_ratio = 0` 更是连业务含义都没有。
"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from app.domain.market import MARKET_FIELDS, MarketMetrics


class TestMarketFields:
    def test_field_order_is_the_display_order(self) -> None:
        assert MARKET_FIELDS == ("change_pct", "turnover_rate", "volume_ratio")


class TestConstruction:
    def test_all_fields_are_optional(self) -> None:
        """只给一个字段也能构造 —— 数据源就是可能只给其中一部分。"""
        metrics = MarketMetrics(symbol="600519", trade_date=date(2026, 9, 18), change_pct=3.2)

        assert metrics.available_fields() == {"change_pct"}
        assert metrics.is_empty is False

    def test_missing_stays_none_and_is_not_zero(self) -> None:
        metrics = MarketMetrics(symbol="600519", trade_date=date(2026, 9, 18), change_pct=3.2)

        assert metrics.turnover_rate is None
        assert metrics.volume_ratio is None
        assert metrics.change_pct == 3.2

    def test_negative_change_is_kept_as_is(self) -> None:
        """跌了就是负的：不取绝对值，也不当成「无数据」。"""
        metrics = MarketMetrics(symbol="600519", trade_date=date(2026, 9, 18), change_pct=-2.5)

        assert metrics.change_pct == -2.5

    def test_zero_is_a_real_value(self) -> None:
        """平盘是 0，不是缺失。"""
        metrics = MarketMetrics(
            symbol="600519", trade_date=date(2026, 9, 18), change_pct=0.0, turnover_rate=0.0
        )

        assert metrics.change_pct == 0.0
        assert metrics.turnover_rate == 0.0
        assert metrics.available_fields() == {"change_pct", "turnover_rate"}

    def test_trade_date_can_be_none(self) -> None:
        metrics = MarketMetrics(symbol="600519", trade_date=None, change_pct=1.0)

        assert metrics.trade_date is None

    def test_empty_symbol_rejected(self) -> None:
        with pytest.raises(ValueError, match="symbol"):
            MarketMetrics(symbol="", trade_date=date(2026, 9, 18))

    def test_datetime_is_rejected_as_trade_date(self) -> None:
        """`datetime` 是 `date` 的子类，但语义不同，必须单独拦住。"""
        with pytest.raises(ValueError, match="trade_date"):
            MarketMetrics(symbol="600519", trade_date=datetime(2026, 9, 18, 15, 0))  # type: ignore[arg-type]

    @pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
    def test_non_finite_numbers_are_rejected(self, value: float) -> None:
        """NaN / Infinity 会让所有数值比较静默变成 False，必须构造失败。"""
        for field in MARKET_FIELDS:
            with pytest.raises(ValueError, match=field):
                MarketMetrics(symbol="600519", trade_date=date(2026, 9, 18), **{field: value})

    def test_boolean_is_rejected(self) -> None:
        """`True` 是 `int` 的实例，但 JSON 里的 `true` 不能变成 1。"""
        with pytest.raises(ValueError, match="volume_ratio"):
            MarketMetrics(symbol="600519", trade_date=date(2026, 9, 18), volume_ratio=True)  # type: ignore[arg-type]

    def test_string_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="turnover_rate"):
            MarketMetrics(symbol="600519", trade_date=date(2026, 9, 18), turnover_rate="5.1")  # type: ignore[arg-type]


class TestIsEmpty:
    def test_all_none_is_empty(self) -> None:
        assert MarketMetrics(symbol="600519", trade_date=None).is_empty is True

    def test_one_value_is_not_empty(self) -> None:
        assert MarketMetrics(symbol="600519", trade_date=None, volume_ratio=1.5).is_empty is False


class TestToDict:
    def test_payload_shape(self) -> None:
        metrics = MarketMetrics(
            symbol="600519",
            trade_date=date(2026, 9, 18),
            change_pct=3.2,
            turnover_rate=5.1,
            volume_ratio=1.5,
        )

        assert metrics.to_dict() == {
            "symbol": "600519",
            "trade_date": "2026-09-18",
            "change_pct": 3.2,
            "turnover_rate": 5.1,
            "volume_ratio": 1.5,
        }

    def test_none_date_is_null(self) -> None:
        assert MarketMetrics(symbol="600519", trade_date=None).to_dict()["trade_date"] is None
