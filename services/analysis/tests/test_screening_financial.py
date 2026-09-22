"""财务数据接入筛选链路的测试（Phase 2B-4A）。

```text
DailyQuote[] ──→ compute_technical_metrics ──→ TechnicalMetrics ─┐
                                                                  ├─→ ScreeningTarget
FinancialMetrics ─────────────────────────────────────────────────┘
                                                                      ↓
                                                              ScreeningEngine
                                                              matched / unmatched
```

重点：

- 财务字段真的能执行（`roe >= 15` / `net_profit_growth >= 20` / `revenue_growth > 10`）；
- 与技术条件可以组合；
- **缺失值是 `None` 而不是 `0`** —— `roe` 缺失时 `roe >= 15` 不成立，
  但 `roe <= 0` 同样不成立，绝不能靠「填 0」蒙混过去；
- 估值字段没有被偷偷接进财务命名空间。
"""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path

import pytest

from app.domain.financial import FinancialMetrics
from app.domain.stock import Exchange, Market, Stock
from app.screening import financial_adapter
from app.screening.domain.fields import FieldCategory, get_field, list_fields
from app.screening.engine import ScreeningEngine
from app.screening.financial_adapter import (
    FINANCIAL_FIELD_SOURCES,
    financial_values,
)
from app.screening.models import ConditionOutcome, ScreeningOutcome, ScreeningTarget
from app.screening.target_adapter import TargetInput, build_target, build_targets
from app.screening.validator import ScreeningValidator
from app.screening.valuation_adapter import valuation_field_names
from tests.fakes import make_financials
from tests.helpers import cond, field_ref, group, make_quotes, rule, zigzag_closes

SAMPLE_STOCK = Stock(
    market=Market.CN,
    exchange=Exchange.SSE,
    symbol="600519",
    name="贵州茅台",
    full_name="贵州茅台酒股份有限公司",
)

#: 注册表里属于财务分类的字段
FINANCIAL_FIELDS = tuple(
    definition.name
    for definition in list_fields()
    if definition.category is FieldCategory.FINANCIAL
)

#: 财务字段支持的全部 operator
NUMERIC_OPERATORS = (">", ">=", "<", "<=", "=", "between")


# ------------------------------------------------------------------ 测试工具


def quotes(count: int = 120, symbol: str = "600519"):
    return make_quotes(zigzag_closes(count), symbol=symbol)


def full_financials(**overrides: object) -> FinancialMetrics:
    values: dict[str, object] = {
        "revenue": 886.0,
        "revenue_growth": 15.8,
        "net_profit": 447.0,
        "net_profit_growth": 15.1,
        "roe": 18.6,
        "operating_cash_flow": 390.0,
        "debt_ratio": 21.3,
    }
    values.update(overrides)
    return make_financials("600519", **values)  # type: ignore[arg-type]


def engine_for(
    financials: FinancialMetrics | None,
    *,
    count: int = 120,
    quotes_: list | None = None,
) -> ScreeningEngine:
    target = build_target(
        SAMPLE_STOCK,
        quotes=quotes_ if quotes_ is not None else quotes(count),
        financials=financials,
    )
    return ScreeningEngine([target])


def run_rule(engine: ScreeningEngine, payload: dict[str, object]) -> ScreeningOutcome:
    report, parsed = ScreeningValidator().inspect(payload)
    assert parsed is not None, [(issue.code, issue.message) for issue in report.errors]
    return engine.run(parsed)


def is_matched(engine: ScreeningEngine, payload: dict[str, object]) -> bool:
    return run_rule(engine, payload).matched_total == 1


def single_outcome(engine: ScreeningEngine, payload: dict[str, object]) -> ConditionOutcome:
    outcome = run_rule(engine, payload)
    matched = outcome.matched or outcome.failed
    [evaluation] = matched
    [condition] = evaluation.outcomes
    return condition


# ------------------------------------------------------------------ 映射契约


class TestFieldMapping:
    def test_covers_exactly_the_registered_financial_fields(self) -> None:
        """注册为财务字段的必须都接上线，反之亦然。"""
        assert set(FINANCIAL_FIELD_SOURCES) == set(FINANCIAL_FIELDS)

    def test_every_mapping_points_at_a_real_attribute(self) -> None:
        for field_name, attribute in FINANCIAL_FIELD_SOURCES.items():
            assert hasattr(full_financials(), attribute), field_name

    def test_covers_every_model_field(self) -> None:
        """`FinancialMetrics` 新加一个字段却忘了接线，这里会失败。"""
        model_fields = {
            field.name
            for field in dataclasses.fields(FinancialMetrics)
            if field.name not in {"symbol", "report_period", "ann_date"}
        }
        assert set(FINANCIAL_FIELD_SOURCES.values()) == model_fields

    def test_valuation_fields_are_not_wired(self) -> None:
        """估值字段本阶段没有数据源，绝不能被当成财务字段接进来。"""
        valuation = set(valuation_field_names())

        assert valuation == {"pe", "pb", "dividend_yield", "market_cap"}
        assert not valuation & set(FINANCIAL_FIELD_SOURCES)

    def test_registry_categories_for_financial_fields(self) -> None:
        for name in FINANCIAL_FIELDS:
            definition = get_field(name)
            assert definition is not None
            assert definition.category is FieldCategory.FINANCIAL, name
            assert definition.executable is True, name


class TestFinancialValues:
    def test_maps_present_values(self) -> None:
        values = financial_values(full_financials())

        assert values["roe"] == 18.6
        assert values["revenue"] == 886.0
        assert set(values) == set(FINANCIAL_FIELDS)

    def test_none_is_omitted_not_written_as_null(self) -> None:
        values = financial_values(full_financials(roe=None, debt_ratio=None))

        assert "roe" not in values
        assert "debt_ratio" not in values
        assert values["revenue"] == 886.0

    def test_none_metrics_gives_empty_mapping(self) -> None:
        assert financial_values(None) == {}

    def test_empty_record_gives_empty_mapping(self) -> None:
        assert financial_values(make_financials("600519")) == {}

    def test_zero_values_are_kept(self) -> None:
        """显式的 0 是有效取值，不能因为「falsy」而被丢掉。"""
        values = financial_values(full_financials(roe=0.0, net_profit=0.0))

        assert values["roe"] == 0.0
        assert values["net_profit"] == 0.0


# ------------------------------------------------------------------ 标的组装


class TestTargetAssembly:
    def test_financial_and_technical_land_in_separate_namespaces(self) -> None:
        target = build_target(SAMPLE_STOCK, quotes=quotes(), financials=full_financials())

        assert target.financial["roe"] == 18.6
        assert target.technical["ma20"] is not None
        # 三个命名空间互不重叠，也没有任何字段跑到顶层
        assert not set(target.financial) & set(target.technical)
        assert target.valuation == {}

    def test_without_financials_the_namespace_stays_empty(self) -> None:
        target = build_target(SAMPLE_STOCK, quotes=quotes())

        assert target.financial == {}
        assert target.value_of("roe") is None
        # 行情还在，技术条件照常
        assert target.technical["ma20"] is not None

    def test_without_quotes_the_technical_namespace_stays_empty(self) -> None:
        target = build_target(SAMPLE_STOCK, financials=full_financials())

        assert target.technical == {}
        assert target.financial["roe"] == 18.6

    def test_with_neither_both_namespaces_are_empty(self) -> None:
        target = build_target(SAMPLE_STOCK)

        assert target.financial == {}
        assert target.technical == {}
        assert target.value_of("roe") is None
        assert target.value_of("ma20") is None

    def test_batch_builder_keeps_order(self) -> None:
        other = Stock(market=Market.CN, exchange=Exchange.SZSE, symbol="000001", name="平安银行")
        targets = build_targets(
            [
                TargetInput(stock=SAMPLE_STOCK, financials=full_financials()),
                TargetInput(stock=other, quotes=quotes(symbol="000001")),
            ]
        )

        assert [target.symbol for target in targets] == ["600519", "000001"]
        assert targets[0].financial["roe"] == 18.6
        assert targets[0].technical == {}
        assert targets[1].technical != {}

    def test_financial_values_are_read_only(self) -> None:
        target = build_target(SAMPLE_STOCK, financials=full_financials())

        with pytest.raises(TypeError):
            target.financial["roe"] = 0.0  # type: ignore[index]

    def test_adapter_does_not_import_indicator_math(self) -> None:
        """财务适配层与组装层都不许自己算指标。"""
        for module in (financial_adapter,):
            tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
            imports = {
                node.module
                for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom) and node.module
            }
            assert not any(name.startswith("app.indicators") for name in imports)


# ------------------------------------------------------------------ 财务筛选


class TestFinancialConditions:
    """三个必测条件：roe / net_profit_growth / revenue_growth。"""

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            (rule(cond("roe", ">=", 15)), True),
            (rule(cond("roe", ">=", 18.6)), True),
            (rule(cond("roe", ">", 18.6)), False),
            (rule(cond("roe", ">=", 30)), False),
            (rule(cond("net_profit_growth", ">=", 20)), False),
            (rule(cond("net_profit_growth", ">=", 15.1)), True),
            (rule(cond("revenue_growth", ">", 10)), True),
            (rule(cond("revenue_growth", ">", 20)), False),
        ],
    )
    def test_thresholds(self, payload: dict[str, object], expected: bool) -> None:
        engine = engine_for(full_financials())

        assert is_matched(engine, payload) is expected

    def test_actual_value_is_reported(self) -> None:
        engine = engine_for(full_financials())

        condition = single_outcome(engine, rule(cond("roe", ">=", 15)))

        assert condition.field == "roe"
        assert condition.actual == 18.6
        assert condition.passed is True

    def test_amount_fields(self) -> None:
        engine = engine_for(full_financials())

        assert is_matched(engine, rule(cond("revenue", ">", 100))) is True
        assert is_matched(engine, rule(cond("net_profit", "between", [400, 500]))) is True
        assert is_matched(engine, rule(cond("operating_cash_flow", "<", 100))) is False
        assert is_matched(engine, rule(cond("debt_ratio", "<=", 30))) is True

    @pytest.mark.parametrize("operator", NUMERIC_OPERATORS)
    def test_every_operator_is_executable(self, operator: str) -> None:
        engine = engine_for(full_financials())
        value: object = [10, 30] if operator == "between" else 15

        condition = single_outcome(engine, rule(cond("roe", operator, value)))

        assert condition.field == "roe"
        assert condition.actual == 18.6

    def test_negative_values_are_comparable(self) -> None:
        engine = engine_for(full_financials(net_profit=-12.0, net_profit_growth=-20.5))

        assert is_matched(engine, rule(cond("net_profit", "<", 0))) is True
        assert is_matched(engine, rule(cond("net_profit_growth", "<", -10))) is True
        assert is_matched(engine, rule(cond("net_profit_growth", ">", 0))) is False

    def test_field_to_field_comparison(self) -> None:
        """净利润小于营业收入这种比较必须能表达。"""
        engine = engine_for(full_financials())

        assert is_matched(engine, rule(cond("net_profit", "<", field_ref("revenue")))) is True

    def test_field_reference_across_namespaces(self) -> None:
        """财务与技术字段之间也能比较：这里用营收与 MA20。"""
        engine = engine_for(full_financials())

        payload = rule(cond("revenue", ">", field_ref("ma20")))
        condition = single_outcome(engine, payload)

        assert condition.actual == 886.0


class TestCombinedConditions:
    def test_financial_and_financial(self) -> None:
        engine = engine_for(full_financials())

        payload = rule(cond("roe", ">=", 15), cond("net_profit_growth", ">=", 20))
        assert is_matched(engine, payload) is False

        payload = rule(cond("roe", ">=", 15), cond("net_profit_growth", ">=", 15))
        assert is_matched(engine, payload) is True

    def test_financial_and_technical(self) -> None:
        """`ROE >= 15 AND MA20 > MA60` —— 跨维度组合必须能跑。"""
        engine = engine_for(full_financials())

        payload = rule(cond("roe", ">=", 15), cond("ma20", ">", field_ref("ma60")))
        outcome = run_rule(engine, payload)

        assert outcome.universe_size == 1
        [evaluation] = outcome.matched + outcome.failed
        assert len(evaluation.outcomes) == 2
        assert {item.field for item in evaluation.outcomes} == {"roe", "ma20"}

    def test_financial_and_technical_or(self) -> None:
        engine = engine_for(full_financials(roe=1.0))

        payload = rule(
            group(cond("roe", ">=", 15), cond("ma20", ">", 0), logic="or"),
        )
        assert is_matched(engine, payload) is True

    def test_not_on_financial_condition(self) -> None:
        engine = engine_for(full_financials(roe=1.0))

        assert is_matched(engine, rule(group(cond("roe", ">=", 15), logic="not"))) is True


class TestMissingData:
    """缺失 → `null` → 不满足。**绝不能变成 0。**"""

    def test_missing_field_fails_with_null_actual(self) -> None:
        engine = engine_for(full_financials(roe=None))

        outcome = run_rule(engine, rule(cond("roe", ">=", 15)))

        assert outcome.matched == ()
        [evaluation] = outcome.failed
        [condition] = evaluation.outcomes
        assert condition.actual is None
        assert condition.passed is False

    def test_missing_is_not_treated_as_zero(self) -> None:
        """关键区分：`<= 0` 在「缺失」与「值就是 0」下的结论完全相反。"""
        missing = engine_for(full_financials(roe=None))
        zero = engine_for(full_financials(roe=0.0))

        less_or_equal = rule(cond("roe", "<=", 0))

        # 缺失 → actual 为 null、不满足
        assert single_outcome(missing, less_or_equal).actual is None
        assert is_matched(missing, less_or_equal) is False
        # 值真的是 0 → 满足
        assert single_outcome(zero, less_or_equal).actual == 0.0
        assert is_matched(zero, less_or_equal) is True

    def test_no_financial_data_at_all(self) -> None:
        engine = engine_for(None)

        outcome = run_rule(engine, rule(cond("roe", ">=", 15)))

        [evaluation] = outcome.failed
        assert evaluation.outcomes[0].actual is None

    def test_missing_financials_do_not_break_technical_conditions(self) -> None:
        """一只标的缺财务，不该影响它的技术条件判断。"""
        engine = engine_for(None)

        assert is_matched(engine, rule(cond("ma20", ">", 0))) is True

    def test_one_condition_missing_does_not_fail_the_others(self) -> None:
        engine = engine_for(full_financials(roe=None))

        outcome = run_rule(
            engine,
            rule(cond("roe", ">=", 15), cond("revenue_growth", ">", 10)),
        )

        [evaluation] = outcome.failed
        by_field = {item.field: item for item in evaluation.outcomes}
        assert by_field["roe"].actual is None
        assert by_field["revenue_growth"].actual == 15.8
        assert by_field["revenue_growth"].passed is True
        # 单条不满足就足以让 AND 整体不满足，但另一条的取值仍照实回传
        assert evaluation.passed is False


class TestMultipleSymbols:
    def test_each_symbol_is_evaluated_independently(self) -> None:
        stocks = [
            SAMPLE_STOCK,
            Stock(market=Market.CN, exchange=Exchange.SZSE, symbol="000001", name="平安银行"),
            Stock(market=Market.CN, exchange=Exchange.SZSE, symbol="000858", name="五粮液"),
        ]
        inputs = [
            TargetInput(stock=stocks[0], quotes=quotes(), financials=full_financials(roe=18.6)),
            TargetInput(stock=stocks[1], quotes=quotes(symbol="000001"), financials=None),
            TargetInput(
                stock=stocks[2],
                quotes=quotes(symbol="000858"),
                financials=make_financials("000858", roe=5.9),
            ),
        ]
        engine = ScreeningEngine(build_targets(inputs))

        outcome = run_rule(engine, rule(cond("roe", ">=", 15)))

        assert outcome.universe_size == 3
        assert [item.target.symbol for item in outcome.matched] == ["600519"]
        assert {item.target.symbol for item in outcome.failed} == {"000001", "000858"}


# ------------------------------------------------------------------ 确定性


class TestDeterminism:
    def test_repeated_runs_are_identical(self) -> None:
        payload = rule(cond("roe", ">=", 15), cond("ma20", ">", field_ref("ma60")))

        first = engine_for(full_financials())
        second = engine_for(full_financials())

        assert run_rule(first, payload).matched == run_rule(second, payload).matched

    def test_target_construction_is_stable(self) -> None:
        assert build_target(
            SAMPLE_STOCK, quotes=quotes(), financials=full_financials()
        ) == build_target(SAMPLE_STOCK, quotes=quotes(), financials=full_financials())


# ------------------------------------------------------------------ 估值边界


class TestValuationStillUnsupported:
    def test_valuation_namespace_is_always_empty(self) -> None:
        target = build_target(SAMPLE_STOCK, quotes=quotes(), financials=full_financials())

        assert target.valuation == {}

    def test_valuation_conditions_cannot_be_satisfied(self) -> None:
        """估值条件在引擎层面仍然评定为不满足 —— 没有数据源就绝不编造。"""
        engine = engine_for(full_financials())

        outcome = run_rule(engine, rule(cond("pe", "<=", 30)))

        [evaluation] = outcome.failed
        assert evaluation.outcomes[0].actual is None

    def test_screening_target_has_exactly_four_namespaces(self) -> None:
        """没有把财务字段塞到顶层：取值只存在于四个命名空间里。"""
        fields = {field.name for field in dataclasses.fields(ScreeningTarget)}

        assert fields == {
            "symbol",
            "name",
            "market",
            "exchange",
            "financial",
            "valuation",
            "market_data",
            "technical",
        }
