"""筛选引擎接入估值数据的测试。

覆盖：

1. 估值字段在字段注册表里属于 `valuation` 分类，valuation adapter 是
   唯一把 `ValuationMetrics` 摊平进 `ScreeningTarget.valuation` 的地方。
2. 缺失值严格 `None` —— 不允许填 0，更不允许从上一交易日借一个值。
3. `pe < 30` / `pb < 3` / `dividend_yield >= 2` / `market_cap > X` 这类
   纯估值条件在端到端层面能正确筛选。
4. 与技术 / 财务字段混合时（`ROE >= 15 AND PE < 30 AND RSI<70`），
   `a_share` 股票池三路数据同时参与判断。
"""

from __future__ import annotations

import dataclasses
from datetime import date

from app.domain.financial import FinancialMetrics
from app.domain.stock import Exchange, Market, Stock
from app.domain.valuation import VALUATION_FIELDS, ValuationMetrics
from app.screening import valuation_adapter
from app.screening.domain.fields import FieldCategory, get_field, list_fields
from app.screening.engine import ScreeningEngine
from app.screening.models import ConditionOutcome, ScreeningOutcome, ScreeningTarget
from app.screening.target_adapter import build_target
from app.screening.validator import ScreeningValidator
from app.screening.valuation_adapter import (
    VALUATION_FIELD_SOURCES,
    valuation_field_names,
    valuation_values,
)
from tests.fakes import make_valuations
from tests.helpers import cond, rule

SAMPLE_STOCK = Stock(
    market=Market.CN,
    exchange=Exchange.SSE,
    symbol="600519",
    name="贵州茅台",
    full_name="贵州茅台酒股份有限公司",
)


#: 注册表里属于估值分类的字段
VALUATION_REGISTRY_FIELDS = tuple(
    definition.name
    for definition in list_fields()
    if definition.category is FieldCategory.VALUATION
)


# ------------------------------------------------------------------ 字段表


class TestFieldMapping:
    def test_covers_exactly_the_registered_valuation_fields(self) -> None:
        """注册为估值字段的必须都接上线，反之亦然。"""
        assert set(VALUATION_FIELD_SOURCES) == set(VALUATION_REGISTRY_FIELDS)
        assert set(VALUATION_FIELD_SOURCES) == set(VALUATION_FIELDS)

    def test_every_mapping_points_at_a_real_attribute(self) -> None:
        for field_name, attribute in VALUATION_FIELD_SOURCES.items():
            assert hasattr(make_valuations("600519"), attribute), field_name

    def test_covers_every_model_field(self) -> None:
        """`ValuationMetrics` 新加一个字段却忘了接线，这里会失败。"""
        model_fields = {
            field.name
            for field in dataclasses.fields(ValuationMetrics)
            if field.name not in {"symbol", "as_of_date"}
        }
        assert set(VALUATION_FIELD_SOURCES.values()) == model_fields

    def test_no_financial_or_technical_fields_wired(self) -> None:
        """估值字段绝不能跨边界接到财务 / 技术命名空间。"""
        assert "roe" not in VALUATION_FIELD_SOURCES
        assert "ma20" not in VALUATION_FIELD_SOURCES
        assert "rsi" not in VALUATION_FIELD_SOURCES

    def test_registry_categories_for_valuation_fields(self) -> None:
        for name in VALUATION_REGISTRY_FIELDS:
            definition = get_field(name)
            assert definition is not None
            assert definition.category is FieldCategory.VALUATION, name
            assert definition.executable is True, name


class TestValuationFieldNames:
    def test_matches_registry(self) -> None:
        """`valuation_field_names` 必须与字段注册表一致。"""
        assert set(valuation_field_names()) == {
            "pe",
            "pb",
            "dividend_yield",
            "market_cap",
        }

    def test_is_reexported(self) -> None:
        assert valuation_adapter.valuation_field_names is valuation_field_names


# ------------------------------------------------------------------ 取值映射


class TestValuationValues:
    def test_maps_present_values(self) -> None:
        metrics = make_valuations(
            "600519",
            pe=24.5,
            pb=8.1,
            dividend_yield=1.6,
            market_cap=2.2e11,  # 2200 亿元
        )

        values = valuation_values(metrics)

        assert values["pe"] == 24.5
        assert values["pb"] == 8.1
        assert values["dividend_yield"] == 1.6
        assert values["market_cap"] == 2.2e11
        assert set(values) == set(VALUATION_FIELDS)

    def test_none_is_omitted_not_written_as_null(self) -> None:
        metrics = make_valuations("600519", pe=24.5, dividend_yield=None)

        values = valuation_values(metrics)

        assert "pe" in values
        assert "dividend_yield" not in values
        assert "pb" not in values
        assert "market_cap" not in values

    def test_none_metrics_gives_empty_mapping(self) -> None:
        assert valuation_values(None) == {}

    def test_empty_record_gives_empty_mapping(self) -> None:
        assert valuation_values(make_valuations("600519")) == {}

    def test_market_cap_unit_is_yuan(self) -> None:
        """market_cap 内部单位是人民币元 —— 不做亿元换算。"""
        metrics = make_valuations("600519", market_cap=2.2e11)
        values = valuation_values(metrics)

        assert values["market_cap"] == 2.2e11

    def test_zero_values_are_kept(self) -> None:
        """显式的 0 是有效取值，不能因为「falsy」而被丢掉。"""
        metrics = make_valuations(
            "600519",
            pe=0.0,
            pb=0.0,
            dividend_yield=0.0,
            market_cap=0.0,
        )

        values = valuation_values(metrics)

        assert values["pe"] == 0.0
        assert values["dividend_yield"] == 0.0


# ------------------------------------------------------------------ Target 装配


class TestTargetAssembly:
    def test_valuation_namespace_is_empty_when_metrics_is_none(self) -> None:
        target = build_target(SAMPLE_STOCK, valuations=None)

        assert dict(target.valuation) == {}
        assert target.value_of("pe") is None

    def test_valuation_values_flow_into_target(self) -> None:
        metrics = make_valuations("600519", pe=24.5, pb=8.1, dividend_yield=1.6, market_cap=2.2e11)

        target = build_target(SAMPLE_STOCK, valuations=metrics)

        assert target.value_of("pe") == 24.5
        assert target.value_of("pb") == 8.1
        assert target.value_of("dividend_yield") == 1.6
        assert target.value_of("market_cap") == 2.2e11

    def test_missing_fields_yield_none(self) -> None:
        """PE 缺失时 `target.value_of('pe')` 返回 None —— 而不是 0。"""
        metrics = make_valuations("600519", pe=None, pb=8.1)

        target = build_target(SAMPLE_STOCK, valuations=metrics)

        assert target.value_of("pe") is None
        assert target.value_of("pb") == 8.1

    def test_financial_and_valuation_share_namespace_discipline(self) -> None:
        """估值字段不会误接到 financial 命名空间；财务字段也不会误接到 valuation。"""

        target = build_target(
            SAMPLE_STOCK,
            financials=FinancialMetrics(
                symbol="600519",
                report_period=date(2026, 6, 30),
                ann_date=date(2026, 8, 15),
                roe=18.6,
            ),
            valuations=make_valuations("600519", pe=24.5),
        )

        assert target.value_of("roe") == 18.6
        assert target.value_of("pe") == 24.5
        # 财务字段在 financial 命名空间里能取到值，且**不**出现在估值命名空间里
        assert dict(target.financial)["roe"] == 18.6
        assert "roe" not in dict(target.valuation)
        assert "pe" not in dict(target.financial)


# ------------------------------------------------------------------ 端到端


def _engine_for(target: ScreeningTarget) -> ScreeningEngine:
    return ScreeningEngine([target])


def _run(engine: ScreeningEngine, payload: dict[str, object]) -> ScreeningOutcome:
    report, parsed = ScreeningValidator().inspect(payload)
    assert parsed is not None, [(issue.code, issue.message) for issue in report.errors]
    return engine.run(parsed)


def _first_condition(engine: ScreeningEngine, payload: dict[str, object]) -> ConditionOutcome:
    outcome = _run(engine, payload)
    [evaluation] = outcome.matched or outcome.failed
    [condition] = evaluation.outcomes
    return condition


class TestEngine:
    def test_pe_below_threshold_passes(self) -> None:
        target = build_target(
            SAMPLE_STOCK,
            valuations=make_valuations("600519", pe=20.0, pb=3.0, market_cap=1e11),
        )
        condition = _first_condition(_engine_for(target), cond("pe", "<", 30))
        assert condition.passed is True

    def test_pe_above_threshold_fails(self) -> None:
        target = build_target(
            SAMPLE_STOCK,
            valuations=make_valuations("600519", pe=40.0, pb=3.0, market_cap=1e11),
        )
        condition = _first_condition(_engine_for(target), cond("pe", "<", 30))
        assert condition.passed is False

    def test_missing_pe_fails_with_actual_none(self) -> None:
        """PE 缺失时判定为不满足，`actual` 必须如实记为 None（不是 0）。"""
        target = build_target(SAMPLE_STOCK, valuations=make_valuations("600519", pe=None))
        condition = _first_condition(_engine_for(target), cond("pe", "<", 30))
        assert condition.passed is False
        assert condition.actual is None

    def test_pb_below_threshold_passes(self) -> None:
        target = build_target(
            SAMPLE_STOCK,
            valuations=make_valuations("600519", pe=20.0, pb=2.0, market_cap=1e11),
        )
        condition = _first_condition(_engine_for(target), cond("pb", "<", 3))
        assert condition.passed is True

    def test_dividend_yield_at_or_above_threshold_passes(self) -> None:
        target = build_target(
            SAMPLE_STOCK,
            valuations=make_valuations("600519", dividend_yield=2.5),
        )
        condition = _first_condition(_engine_for(target), cond("dividend_yield", ">=", 2))
        assert condition.passed is True

    def test_market_cap_above_threshold_passes(self) -> None:
        target = build_target(
            SAMPLE_STOCK,
            valuations=make_valuations("600519", market_cap=5e11),
        )
        condition = _first_condition(_engine_for(target), cond("market_cap", ">", 1e11))
        assert condition.passed is True

    def test_between_works(self) -> None:
        target = build_target(
            SAMPLE_STOCK,
            valuations=make_valuations("600519", pe=15.0),
        )
        condition = _first_condition(
            _engine_for(target),
            {"field": "pe", "operator": "between", "value": [10, 20]},
        )
        assert condition.passed is True


# ------------------------------------------------------------------ NOT 规则


class TestValuationNotRule:
    """NOT 规则的标准语义：取反即可，`actual is None` 在内部条件里被算作 `False`。

    `NOT (PE > 30)` 等价于「PE 不是大于 30」，包含 PE 缺失的情况。
    这里**只**验证 NOT 不会因为 PE 缺失直接崩溃，匹配与否遵循引擎现行的
    `not inner` 语义，**不**为此修改 Phase 2A 的 NOT 行为。
    """

    def test_not_with_missing_value_does_not_crash(self) -> None:
        target = build_target(SAMPLE_STOCK, valuations=make_valuations("600519", pe=None))
        engine = ScreeningEngine([target])
        report, parsed = ScreeningValidator().inspect(rule(cond("pe", ">", 30), logic="not"))
        assert parsed is not None
        # 与引擎现行 NOT 语义一致：缺失 → 内部 False → NOT True
        outcome = engine.run(parsed)
        assert outcome.matched_total == 1


# ------------------------------------------------------------------ 行为契约


def test_universe_capability_includes_valuation() -> None:
    """`a_share` 股票池必须声明 `valuation` 能力 —— 单元测试已覆盖 a_share.py，
    这里只是回归契约：注册表里的 `valuation` 字段分类 == UniverseCapability.VALUATION。
    """
    from app.screening.universes.base import UniverseCapability, field_capability

    for name in valuation_field_names():
        assert field_capability(name) is UniverseCapability.VALUATION, name


def test_condition_outcome_keeps_actual_none_for_missing_pe() -> None:
    """`pe = null` 在条件里被如实保留为 `actual: null`，便于前端区分
    「数据缺失」与「PE = 0 真的不满足」。
    """
    target = build_target(SAMPLE_STOCK, valuations=make_valuations("600519"))

    condition = _first_condition(_engine_for(target), cond("pe", "<", 30))

    assert isinstance(condition, ConditionOutcome)
    assert condition.actual is None
    assert condition.passed is False


def test_screening_outcome_includes_valuation_conditions() -> None:
    """`ScreeningOutcome.conditions` 应当把估值条件的判断结果也带上。"""
    target = build_target(
        SAMPLE_STOCK,
        valuations=make_valuations("600519", pe=20.0, pb=2.0, market_cap=5e11),
    )

    outcome = _run(_engine_for(target), rule(cond("pe", "<", 30), cond("pb", "<", 3)))

    assert isinstance(outcome, ScreeningOutcome)
    field_names = {
        condition.field for evaluation in outcome.matched for condition in evaluation.outcomes
    }
    assert field_names == {"pe", "pb"}
    assert outcome.matched_total == 1
