"""估值领域模型测试。

重点在两件事：

1. **缺失值必须是 `None` 而不是 `0`** —— `pe = 0` 与 `pe = 缺失`
   在 `pe < 30` / `pe > 50` 这类条件下会得出相反结论。亏损公司
   的 PE 不可用是**正常情况**，必须允许缺失。
2. **market_cap 内部单位统一为人民币元** —— 数据源是亿元 / 万元 /
   元都可以，Provider 负责换算，调用方只看到同一个单位。
"""

from __future__ import annotations

import math
from datetime import date, datetime

import pytest

from app.domain.valuation import VALUATION_FIELDS, ValuationMetrics, is_finite_number


def metrics(**overrides: object) -> ValuationMetrics:
    values: dict[str, object] = {
        "symbol": "600519",
        "as_of_date": date(2026, 9, 19),
    }
    values.update(overrides)
    return ValuationMetrics(**values)  # type: ignore[arg-type]


class TestFieldSet:
    def test_declares_exactly_the_first_version_fields(self) -> None:
        """第一版只有 4 个字段 —— 估值之外的不能混入。"""
        assert VALUATION_FIELDS == (
            "pe",
            "pb",
            "dividend_yield",
            "market_cap",
        )

    def test_dataclass_fields_match_the_declared_list(self) -> None:
        """声明的字段清单与真实字段必须一一对应，防止漏改一处。"""
        import dataclasses

        numeric = {
            field.name
            for field in dataclasses.fields(ValuationMetrics)
            if field.name not in {"symbol", "as_of_date"}
        }
        assert numeric == set(VALUATION_FIELDS)

    def test_no_financial_fields(self) -> None:
        """估值字段集不能混入财务字段 —— 那是 `FinancialMetrics` 的职责。"""
        import dataclasses

        names = {field.name for field in dataclasses.fields(ValuationMetrics)}
        assert not names & {
            "revenue",
            "net_profit",
            "roe",
            "operating_cash_flow",
            "debt_ratio",
        }


class TestSuccessfulConstruction:
    def test_keeps_symbol_and_as_of_date(self) -> None:
        record = metrics()

        assert record.symbol == "600519"
        assert record.as_of_date == date(2026, 9, 19)

    def test_available_fields_only_lists_present_values(self) -> None:
        record = metrics(pe=24.5, pb=8.1)

        assert record.available_fields() == {"pe", "pb"}
        assert record.is_empty is False

    def test_as_of_date_is_optional(self) -> None:
        """`as_of_date` 是「行情对应的交易日」，数据源没给时也允许构造。"""
        record = metrics(as_of_date=None)

        assert record.as_of_date is None

    def test_to_dict_uses_iso_dates_and_keeps_nulls(self) -> None:
        payload = metrics(pe=24.5, pb=8.1).to_dict()

        assert payload["as_of_date"] == "2026-09-19"
        assert payload["pe"] == 24.5
        assert payload["pb"] == 8.1
        assert payload["dividend_yield"] is None
        assert payload["market_cap"] is None
        assert set(payload) == {"symbol", "as_of_date", *VALUATION_FIELDS}

    def test_to_dict_without_as_of_date(self) -> None:
        assert metrics(as_of_date=None).to_dict()["as_of_date"] is None

    def test_negative_pe_is_allowed(self) -> None:
        """亏损公司 PE 可能为负，这是真实存在的情况。"""
        record = metrics(pe=-12.3)

        assert record.pe == -12.3

    def test_market_cap_accepts_yuan_unit(self) -> None:
        """market_cap 内部单位是人民币元 —— 不允许「亿元」直接传进来。

        以贵州茅台 2200 亿元为例：内部必须存储 2200_0000_0000 元。
        """
        record = metrics(market_cap=2.2e11)  # 2200 亿元 = 2.2e11 元

        assert record.market_cap == 2.2e11

    def test_dividend_yield_zero_is_preserved(self) -> None:
        """股息率 = 0 是有效值（不分红的公司），不能因为 falsy 被丢失。"""
        record = metrics(dividend_yield=0.0)

        assert record.dividend_yield == 0.0


class TestEmptyAndMissing:
    def test_all_fields_missing_is_empty(self) -> None:
        record = metrics()

        assert record.is_empty is True
        assert record.available_fields() == frozenset()

    def test_missing_is_none_not_zero(self) -> None:
        record = metrics()

        for name in VALUATION_FIELDS:
            value = getattr(record, name)
            assert value is None, name
            assert value != 0, name


class TestValidation:
    def test_empty_symbol_rejected(self) -> None:
        with pytest.raises(ValueError, match="symbol 不能为空"):
            metrics(symbol="")

    def test_datetime_is_rejected(self) -> None:
        """`datetime` 是 `date` 的子类，不显式拦住会被当成合法日期。"""
        with pytest.raises(ValueError, match="必须是日期"):
            metrics(as_of_date=datetime(2026, 9, 19, 12, 0))

    def test_non_date_rejected(self) -> None:
        with pytest.raises(ValueError, match="必须是日期"):
            metrics(as_of_date="2026-09-19")  # type: ignore[arg-type]

    def test_boolean_is_rejected(self) -> None:
        """Python 里 `True` 是 `int` 的实例，不能当成 1 混进估值字段。"""
        with pytest.raises(ValueError, match="必须是有限数值或 None"):
            metrics(pe=True)

    def test_nan_is_rejected(self) -> None:
        """NaN 会让所有比较静默变成 False —— 必须挡在构造期。"""
        with pytest.raises(ValueError, match="必须是有限数值或 None"):
            metrics(pe=math.nan)

    def test_infinity_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="必须是有限数值或 None"):
            metrics(pb=math.inf)

    def test_non_numeric_string_rejected(self) -> None:
        with pytest.raises(ValueError, match="必须是有限数值或 None"):
            metrics(pe="很高")  # type: ignore[arg-type]

    def test_error_message_names_the_field(self) -> None:
        with pytest.raises(ValueError, match="dividend_yield"):
            metrics(dividend_yield=math.nan)

    def test_int_values_are_accepted(self) -> None:
        record = metrics(pe=24)

        assert record.pe == 24


class TestIsFiniteNumber:
    @pytest.mark.parametrize("value", [0, 1, -1, 1.5, -0.0, 1e12])
    def test_accepts_real_numbers(self, value: float) -> None:
        assert is_finite_number(value) is True

    @pytest.mark.parametrize("value", [True, False, None, "1", math.nan, math.inf, -math.inf])
    def test_rejects_everything_else(self, value: object) -> None:
        assert is_finite_number(value) is False
