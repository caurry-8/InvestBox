"""筛选引擎接入当日行情指标（涨跌幅 / 换手率 / 量比）的测试。

覆盖五件事：

1. 字段注册表：三个字段存在、是普通数值型、可执行、operator 是常规比较符。
2. 映射契约：注册为「行情」分类的字段必须都接上线，反之亦然。
3. 缺失语义：数据源没给值就是 `None`，**不是 0** ——
   `change_pct = 0`（平盘）与 `change_pct = 缺失` 在 `change_pct >= 0` 下结论相反。
4. 边界值与全部比较符：`>` / `>=` / `<` / `<=` / `=` / `between`。
5. 与其它维度混合时不串味（行情字段不会出现在财务 / 估值 / 技术命名空间里）。
"""

from __future__ import annotations

import pytest

from app.domain.market import MARKET_FIELDS
from app.domain.stock import Exchange, Market, Stock
from app.screening import market_adapter
from app.screening.domain.fields import FieldCategory, FieldKind, get_field, list_fields
from app.screening.engine import ScreeningEngine
from app.screening.market_adapter import (
    MARKET_FIELD_SOURCES,
    market_field_names,
    market_values,
)
from app.screening.models import ConditionOutcome, ScreeningOutcome, ScreeningTarget
from app.screening.target_adapter import build_target
from app.screening.universes.base import UniverseCapability, field_capability
from app.screening.validator import ScreeningValidator
from tests.fakes import make_market
from tests.helpers import cond, group, rule

SAMPLE_STOCK = Stock(
    market=Market.CN,
    exchange=Exchange.SSE,
    symbol="600519",
    name="贵州茅台",
    full_name="贵州茅台酒股份有限公司",
)

#: 注册表里属于行情分类的字段
MARKET_REGISTRY_FIELDS = tuple(
    definition.name for definition in list_fields() if definition.category is FieldCategory.MARKET
)


# ------------------------------------------------------------------ 字段注册表


class TestRegistry:
    def test_three_fields_are_registered(self) -> None:
        assert set(MARKET_REGISTRY_FIELDS) == {"change_pct", "turnover_rate", "volume_ratio"}

    @pytest.mark.parametrize(
        ("name", "label", "unit"),
        [
            ("change_pct", "涨跌幅", "%"),
            ("turnover_rate", "换手率", "%"),
            ("volume_ratio", "量比", ""),
        ],
    )
    def test_metadata(self, name: str, label: str, unit: str) -> None:
        definition = get_field(name)

        assert definition is not None
        assert definition.label == label
        assert definition.unit == unit
        assert definition.category is FieldCategory.MARKET
        assert definition.kind is FieldKind.NUMERIC
        assert definition.numeric_comparable is True

    @pytest.mark.parametrize("name", ["change_pct", "turnover_rate", "volume_ratio"])
    def test_is_a_plain_executable_numeric_field(self, name: str) -> None:
        definition = get_field(name)

        assert definition is not None
        assert definition.executable is True
        assert definition.unsupported_reason == ""
        assert definition.is_numeric is True

    @pytest.mark.parametrize("name", ["change_pct", "turnover_rate", "volume_ratio"])
    def test_supports_the_standard_comparison_operators(self, name: str) -> None:
        """任务书要求的就是这套：`> >= < <= =`（外加既有的 between / above / below）。"""
        definition = get_field(name)

        assert definition is not None
        allowed = {operator.value for operator in definition.operators}
        assert {">", ">=", "<", "<=", "="} <= allowed

    @pytest.mark.parametrize("name", ["change_pct", "turnover_rate", "volume_ratio"])
    def test_needs_the_market_capability(self, name: str) -> None:
        """能力必须落在新的 market 分组上，而不是技术或估值。"""
        assert field_capability(name) is UniverseCapability.MARKET

    def test_change_pct_is_allowed_to_be_negative(self) -> None:
        """跌了是负数，下界不能是 0，否则一次下跌就会被判成「规则非法」。"""
        definition = get_field("change_pct")

        assert definition is not None
        assert definition.min_value is not None and definition.min_value < 0

    def test_volume_ratio_has_no_unit(self) -> None:
        """量比是比值，没有单位 —— 写个「倍」会让用户以为它是倍数指标。"""
        definition = get_field("volume_ratio")

        assert definition is not None
        assert definition.unit == ""


# ------------------------------------------------------------------ 映射契约


class TestFieldMapping:
    def test_covers_exactly_the_registered_market_fields(self) -> None:
        """注册为行情字段的必须都接上线，反之亦然。"""
        assert set(MARKET_FIELD_SOURCES) == set(MARKET_REGISTRY_FIELDS)
        assert set(MARKET_FIELD_SOURCES) == set(MARKET_FIELDS)

    def test_market_field_names_comes_from_the_registry(self) -> None:
        assert set(market_field_names()) == {"change_pct", "turnover_rate", "volume_ratio"}

    def test_adapter_is_the_single_source(self) -> None:
        assert market_adapter.market_field_names is market_field_names
        assert market_adapter.market_values is market_values

    def test_market_fields_do_not_leak_into_other_namespaces(self) -> None:
        for name in market_field_names():
            assert name not in {"roe", "pe", "ma20", "rsi", "volume"}


class TestMarketValues:
    def test_none_metrics_gives_empty_mapping(self) -> None:
        assert market_values(None) == {}

    def test_only_present_fields_are_written(self) -> None:
        values = market_values(make_market("600519", change_pct=3.2, volume_ratio=None))

        assert values == {"change_pct": 3.2}

    def test_zero_is_kept(self) -> None:
        """0 是有值，不是缺失 —— 不能因为「假值」就丢掉。"""
        values = market_values(make_market("600519", change_pct=0.0, turnover_rate=0.0))

        assert values == {"change_pct": 0.0, "turnover_rate": 0.0}

    def test_negative_value_is_kept(self) -> None:
        assert market_values(make_market("600519", change_pct=-3.5)) == {"change_pct": -3.5}


# ------------------------------------------------------------------ 标的装配


class TestTargetAssembly:
    def test_namespace_is_empty_when_metrics_is_none(self) -> None:
        target = build_target(SAMPLE_STOCK, markets=None)

        assert dict(target.market_data) == {}
        assert target.value_of("change_pct") is None

    def test_values_flow_into_target(self) -> None:
        metrics = make_market("600519", change_pct=3.2, turnover_rate=5.1, volume_ratio=1.5)

        target = build_target(SAMPLE_STOCK, markets=metrics)

        assert target.value_of("change_pct") == 3.2
        assert target.value_of("turnover_rate") == 5.1
        assert target.value_of("volume_ratio") == 1.5
        assert dict(target.market_data) == {
            "change_pct": 3.2,
            "turnover_rate": 5.1,
            "volume_ratio": 1.5,
        }

    def test_missing_field_yields_none_not_zero(self) -> None:
        metrics = make_market("600519", change_pct=3.2, turnover_rate=None, volume_ratio=None)

        target = build_target(SAMPLE_STOCK, markets=metrics)

        assert target.value_of("turnover_rate") is None
        assert target.value_of("volume_ratio") is None
        assert target.value_of("change_pct") == 3.2

    def test_market_fields_stay_out_of_other_namespaces(self) -> None:
        target = build_target(
            SAMPLE_STOCK,
            markets=make_market("600519", change_pct=3.2),
        )

        assert "change_pct" not in dict(target.financial)
        assert "change_pct" not in dict(target.valuation)
        assert "change_pct" not in dict(target.technical)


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


def target(**fields: float | None) -> ScreeningTarget:
    return build_target(SAMPLE_STOCK, markets=make_market("600519", **fields))


class TestSingleCondition:
    @pytest.mark.parametrize(
        ("name", "value"),
        [("change_pct", 3.2), ("turnover_rate", 5.1), ("volume_ratio", 1.5)],
    )
    def test_above_threshold_passes(self, name: str, value: float) -> None:
        condition = _first_condition(_engine_for(target(**{name: value})), cond(name, ">", 1))
        assert condition.passed is True
        assert condition.actual == value

    @pytest.mark.parametrize(
        ("name", "value"),
        [("change_pct", 0.5), ("turnover_rate", 0.5), ("volume_ratio", 0.5)],
    )
    def test_below_threshold_fails(self, name: str, value: float) -> None:
        condition = _first_condition(_engine_for(target(**{name: value})), cond(name, ">", 1))
        assert condition.passed is False

    def test_missing_value_fails_with_actual_none(self) -> None:
        """缺失一律判定为不满足，`actual` 如实记为 None。"""
        condition = _first_condition(
            _engine_for(target(turnover_rate=None)), cond("turnover_rate", ">", 1)
        )

        assert condition.passed is False
        assert condition.actual is None

    def test_missing_is_not_treated_as_zero(self) -> None:
        """`换手率 >= 0` 在缺失时**不能**通过 —— 否则「没数据」会被当成「满足」。"""
        condition = _first_condition(
            _engine_for(target(turnover_rate=None)), cond("turnover_rate", ">=", 0)
        )

        assert condition.passed is False
        assert condition.actual is None

    def test_zero_value_passes_a_zero_threshold(self) -> None:
        """但真正取到 0 时，「>= 0」必须通过 —— 0 是有值。"""
        condition = _first_condition(
            _engine_for(target(change_pct=0.0)), cond("change_pct", ">=", 0)
        )

        assert condition.passed is True
        assert condition.actual == 0.0

    def test_negative_change_can_pass_a_negative_threshold(self) -> None:
        condition = _first_condition(
            _engine_for(target(change_pct=-3.0)), cond("change_pct", "<", -2)
        )

        assert condition.passed is True


class TestOperators:
    """全部比较符都要能用 —— 这三个字段是普通数值字段，不该有任何例外。"""

    @pytest.mark.parametrize(
        ("operator", "expected", "value", "passed"),
        [
            (">", 3, 3.2, True),
            (">", 4, 3.2, False),
            (">=", 3.2, 3.2, True),
            (">=", 3.3, 3.2, False),
            ("<", 4, 3.2, True),
            ("<", 3, 3.2, False),
            ("<=", 3.2, 3.2, True),
            ("<=", 3.1, 3.2, False),
            ("=", 3.2, 3.2, True),
            ("=", 3.3, 3.2, False),
            ("above", 3, 3.2, True),
            ("below", 4, 3.2, True),
        ],
    )
    def test_change_pct(self, operator: str, expected: float, value: float, passed: bool) -> None:
        condition = _first_condition(
            _engine_for(target(change_pct=value)),
            {"field": "change_pct", "operator": operator, "value": expected},
        )

        assert condition.passed is passed

    def test_between_is_inclusive_on_both_ends(self) -> None:
        engine = _engine_for(target(turnover_rate=5.0))

        assert (
            _first_condition(
                engine, {"field": "turnover_rate", "operator": "between", "value": [5, 10]}
            ).passed
            is True
        )
        assert (
            _first_condition(
                engine, {"field": "turnover_rate", "operator": "between", "value": [1, 5]}
            ).passed
            is True
        )
        assert (
            _first_condition(
                engine, {"field": "turnover_rate", "operator": "between", "value": [6, 10]}
            ).passed
            is False
        )

    def test_boundary_values(self) -> None:
        """正好等于阈值时，`>` 与 `>=` 必须给出不同结论。"""
        engine = _engine_for(target(volume_ratio=1.5))

        assert _first_condition(engine, cond("volume_ratio", ">", 1.5)).passed is False
        assert _first_condition(engine, cond("volume_ratio", ">=", 1.5)).passed is True


class TestAndCombination:
    def test_all_three_conditions_pass(self) -> None:
        engine = _engine_for(target(change_pct=3.2, turnover_rate=5.1, volume_ratio=1.8))

        outcome = _run(
            engine,
            rule(
                cond("change_pct", ">", 3),
                cond("turnover_rate", ">", 5),
                cond("volume_ratio", ">", 1.5),
            ),
        )

        assert outcome.matched_total == 1
        [evaluation] = outcome.matched
        assert [item.field for item in evaluation.outcomes] == [
            "change_pct",
            "turnover_rate",
            "volume_ratio",
        ]
        assert all(item.passed for item in evaluation.outcomes)

    def test_one_failing_condition_blocks_the_match(self) -> None:
        engine = _engine_for(target(change_pct=3.2, turnover_rate=5.1, volume_ratio=1.8))

        outcome = _run(
            engine,
            rule(
                cond("change_pct", ">", 3),
                cond("turnover_rate", ">", 6),
                cond("volume_ratio", ">", 1.5),
            ),
        )

        assert outcome.matched_total == 0
        assert outcome.rule_statistics[1].failed_count == 1

    def test_missing_field_in_an_and_rule_is_insufficient_not_a_match(self) -> None:
        """一条指标缺失时整条 AND 不成立 —— 不能因为「只缺一个」就放过。"""
        engine = _engine_for(target(change_pct=3.2, turnover_rate=None, volume_ratio=1.8))

        outcome = _run(
            engine,
            rule(
                cond("change_pct", ">", 3),
                cond("turnover_rate", ">", 5),
                cond("volume_ratio", ">", 1.5),
            ),
        )

        assert outcome.matched_total == 0

    def test_or_combination_still_works(self) -> None:
        engine = _engine_for(target(change_pct=3.2, turnover_rate=None, volume_ratio=None))

        outcome = _run(
            engine,
            group(cond("change_pct", ">", 3), cond("turnover_rate", ">", 5), logic="or"),
        )

        assert outcome.matched_total == 1

    def test_not_combination_still_works(self) -> None:
        engine = _engine_for(target(change_pct=-3.2))

        outcome = _run(engine, group(cond("change_pct", ">", 0), logic="not"))

        assert outcome.matched_total == 1


class TestValidator:
    def test_unknown_operator_is_rejected(self) -> None:
        report = ScreeningValidator().validate(
            {"field": "change_pct", "operator": "rising", "value": None}
        )

        assert report.valid is False
        assert report.errors[0].code == "OPERATOR_NOT_ALLOWED"

    def test_missing_value_is_rejected(self) -> None:
        report = ScreeningValidator().validate({"field": "turnover_rate", "operator": ">="})

        assert report.valid is False
        assert report.errors[0].code == "MISSING_VALUE"

    def test_out_of_range_is_rejected(self) -> None:
        report = ScreeningValidator().validate(cond("turnover_rate", ">=", -1))

        assert report.valid is False
        assert report.errors[0].code == "VALUE_OUT_OF_RANGE"

    def test_negative_change_pct_is_accepted(self) -> None:
        report = ScreeningValidator().validate(cond("change_pct", "<", -2))

        assert report.valid is True

    @pytest.mark.parametrize("name", ["change_pct", "turnover_rate", "volume_ratio"])
    def test_referenced_fields_are_recognised(self, name: str) -> None:
        report = ScreeningValidator().validate(cond(name, ">", 1))

        assert report.valid is True
        assert name in report.referenced_fields
