"""财务领域模型测试。

重点在两件事：

1. **报告期与公告日期不能混淆** —— 报表不可能在报告期结束之前公告，
   出现这种情况说明数据源串了行，必须报错而不是照单全收。
2. **缺失值必须是 `None` 而不是 `0`** —— `roe = 0` 与 `roe = 缺失`
   在 `roe <= 0` / `roe > 0` 这类条件下会得出相反结论。
"""

from __future__ import annotations

import math
from datetime import date, datetime

import pytest

from app.domain.financial import FINANCIAL_FIELDS, FinancialMetrics, is_finite_number


def metrics(**overrides: object) -> FinancialMetrics:
    values: dict[str, object] = {
        "symbol": "600519",
        "report_period": date(2026, 6, 30),
        "ann_date": date(2026, 8, 15),
    }
    values.update(overrides)
    return FinancialMetrics(**values)  # type: ignore[arg-type]


class TestFieldSet:
    def test_declares_exactly_the_first_version_fields(self) -> None:
        """第一版只有 7 个字段 —— 估值一律不在内。"""
        assert FINANCIAL_FIELDS == (
            "revenue",
            "revenue_growth",
            "net_profit",
            "net_profit_growth",
            "roe",
            "operating_cash_flow",
            "debt_ratio",
        )

    def test_dataclass_fields_match_the_declared_list(self) -> None:
        """声明的字段清单与真实字段必须一一对应，防止漏改一处。"""
        import dataclasses

        numeric = {
            field.name
            for field in dataclasses.fields(FinancialMetrics)
            if field.name not in {"symbol", "report_period", "ann_date"}
        }
        assert numeric == set(FINANCIAL_FIELDS)

    def test_no_valuation_fields(self) -> None:
        import dataclasses

        names = {field.name for field in dataclasses.fields(FinancialMetrics)}
        assert not names & {"pe", "pb", "dividend_yield", "market_cap"}


class TestSuccessfulConstruction:
    def test_keeps_report_period_and_ann_date_apart(self) -> None:
        record = metrics()

        assert record.report_period == date(2026, 6, 30)
        assert record.ann_date == date(2026, 8, 15)
        assert record.report_period != record.ann_date

    def test_available_fields_only_lists_present_values(self) -> None:
        record = metrics(revenue=886.0, roe=18.6)

        assert record.available_fields() == {"revenue", "roe"}
        assert record.is_empty is False

    def test_ann_date_is_optional(self) -> None:
        record = metrics(ann_date=None)

        assert record.ann_date is None

    def test_to_dict_uses_iso_dates_and_keeps_nulls(self) -> None:
        payload = metrics(revenue=886.0).to_dict()

        assert payload["report_period"] == "2026-06-30"
        assert payload["ann_date"] == "2026-08-15"
        assert payload["revenue"] == 886.0
        assert payload["roe"] is None
        assert payload["ann_date"] is not None
        assert set(payload) == {"symbol", "report_period", "ann_date", *FINANCIAL_FIELDS}

    def test_to_dict_without_ann_date(self) -> None:
        assert metrics(ann_date=None).to_dict()["ann_date"] is None

    def test_negative_values_are_allowed(self) -> None:
        """净利润、增长率、ROE 都可能为负，不能拿「必须为正」去卡真实数据。"""
        record = metrics(net_profit=-12.0, net_profit_growth=-20.5, roe=-3.1)

        assert record.net_profit == -12.0
        assert record.roe == -3.1

    def test_debt_ratio_above_100_is_allowed(self) -> None:
        """资不抵债的公司资产负债率会超过 100%，这是真实存在的情况。"""
        record = metrics(debt_ratio=118.4)

        assert record.debt_ratio == 118.4


class TestEmptyAndMissing:
    def test_all_fields_missing_is_empty(self) -> None:
        record = metrics()

        assert record.is_empty is True
        assert record.available_fields() == frozenset()

    def test_missing_is_none_not_zero(self) -> None:
        record = metrics()

        for name in FINANCIAL_FIELDS:
            value = getattr(record, name)
            assert value is None, name
            assert value != 0, name

    def test_zero_is_preserved_as_zero(self) -> None:
        """显式的 0 与缺失是两件事，不能互相顶替。"""
        record = metrics(roe=0.0)

        assert record.roe == 0.0
        assert record.roe is not None
        assert record.available_fields() == {"roe"}


class TestValidation:
    def test_empty_symbol_rejected(self) -> None:
        with pytest.raises(ValueError, match="symbol 不能为空"):
            metrics(symbol="")

    def test_ann_date_before_report_period_rejected(self) -> None:
        """报表不可能在报告期结束之前公告 —— 报错而不是照单全收。"""
        with pytest.raises(ValueError, match="早于报告期"):
            metrics(report_period=date(2026, 6, 30), ann_date=date(2026, 5, 1))

    def test_ann_date_equal_to_report_period_is_allowed(self) -> None:
        record = metrics(report_period=date(2026, 6, 30), ann_date=date(2026, 6, 30))

        assert record.ann_date == record.report_period

    def test_datetime_is_rejected(self) -> None:
        """`datetime` 是 `date` 的子类，不显式拦住会被当成合法日期。"""
        with pytest.raises(ValueError, match="必须是日期"):
            metrics(report_period=datetime(2026, 6, 30, 12, 0))

    def test_non_date_rejected(self) -> None:
        with pytest.raises(ValueError, match="必须是日期"):
            metrics(report_period="2026-06-30")  # type: ignore[arg-type]

    def test_boolean_is_rejected(self) -> None:
        """Python 里 `True` 是 `int` 的实例，不能当成 1 混进财务字段。"""
        with pytest.raises(ValueError, match="必须是有限数值或 None"):
            metrics(roe=True)

    def test_nan_is_rejected(self) -> None:
        """NaN 会让所有比较静默变成 False —— 必须挡在构造期。"""
        with pytest.raises(ValueError, match="必须是有限数值或 None"):
            metrics(roe=math.nan)

    def test_infinity_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="必须是有限数值或 None"):
            metrics(revenue=math.inf)

    def test_non_numeric_string_rejected(self) -> None:
        with pytest.raises(ValueError, match="必须是有限数值或 None"):
            metrics(roe="很高")  # type: ignore[arg-type]

    def test_error_message_names_the_field(self) -> None:
        with pytest.raises(ValueError, match="revenue_growth"):
            metrics(revenue_growth=math.nan)

    def test_int_values_are_accepted(self) -> None:
        record = metrics(revenue=886)

        assert record.revenue == 886


class TestIsFiniteNumber:
    @pytest.mark.parametrize("value", [0, 1, -1, 1.5, -0.0, 1e12])
    def test_accepts_real_numbers(self, value: float) -> None:
        assert is_finite_number(value) is True

    @pytest.mark.parametrize("value", [True, False, None, "1", math.nan, math.inf, -math.inf])
    def test_rejects_everything_else(self, value: object) -> None:
        assert is_finite_number(value) is False
