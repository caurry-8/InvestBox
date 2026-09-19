"""ScreeningEngine 执行测试。

覆盖需求里列出的执行场景：简单条件、AND、OR、嵌套逻辑、NOT、
无结果、全部通过，以及「可解释性」与「筛选与评分分离」。
"""

from __future__ import annotations

from app.domain.stock import Exchange, Market
from app.screening.engine import ScreeningEngine
from app.screening.models import ScreeningOutcome, ScreeningTarget
from app.screening.validator import ScreeningValidator
from tests.helpers import cond, group, rule


def run(
    engine: ScreeningEngine,
    validator: ScreeningValidator,
    payload: dict[str, object],
) -> ScreeningOutcome:
    """先校验再执行，保证测试走的路径和 API 一致。"""
    report, parsed = validator.inspect(payload)
    assert report.valid, [issue.message for issue in report.errors]
    assert parsed is not None
    return engine.run(parsed)


def matched_names(outcome: ScreeningOutcome) -> list[str]:
    return [item.target.name for item in outcome.matched]


def evaluate(
    engine: ScreeningEngine,
    validator: ScreeningValidator,
    payload: dict[str, object],
    symbol: str,
):
    outcome = run(engine, validator, payload)
    for item in (*outcome.matched, *outcome.failed):
        if item.target.symbol == symbol:
            return item
    raise AssertionError(f"{symbol} 不在结果中")


class TestSimpleConditions:
    """简单条件。"""

    def test_single_numeric_condition(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        outcome = run(screening_engine, screening_validator, rule(cond("roe", ">=", 15)))
        assert outcome.universe_size == 16
        assert len(outcome.matched) == 9
        assert "贵州茅台" in matched_names(outcome)
        assert "工商银行" not in matched_names(outcome)

    def test_between(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        outcome = run(screening_engine, screening_validator, rule(cond("roe", "between", [15, 25])))
        names = matched_names(outcome)
        # 34.2（茅台）、30.1（迈瑞）、25.3（五粮液）都在区间外
        assert "贵州茅台" not in names
        assert "迈瑞医疗" not in names
        assert "五粮液" not in names
        assert "招商银行" in names  # 16.3

    def test_equality(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        outcome = run(screening_engine, screening_validator, rule(cond("roe", "=", 16.3)))
        assert matched_names(outcome) == ["招商银行"]


class TestLogicalCombination:
    """AND / OR / 嵌套 / NOT。"""

    def test_and(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        outcome = run(
            screening_engine,
            screening_validator,
            rule(cond("roe", ">=", 15), cond("pe", "<=", 30)),
        )
        assert len(outcome.matched) == 6
        assert matched_names(outcome) == [
            "贵州茅台",
            "招商银行",
            "五粮液",
            "海康威视",
            "长江电力",
            "迈瑞医疗",
        ]

    def test_or(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        outcome = run(
            screening_engine,
            screening_validator,
            rule(cond("pe", "<=", 20), cond("pb", "<=", 3), logic="or"),
        )
        names = matched_names(outcome)
        assert len(names) == 9
        # 只满足 PB 的标的也应入选
        assert "京东方A" in names
        # 只满足 PE 的标的也应入选
        assert "牧原股份" in names

    def test_nested_logic(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        payload = rule(
            cond("roe", ">=", 15),
            group(cond("pe", "<=", 30), cond("pb", "<=", 4), logic="or"),
        )
        outcome = run(screening_engine, screening_validator, payload)
        assert len(outcome.matched) == 6

    def test_not(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        payload = rule(group(cond("debt_ratio", ">", 70), logic="not"))
        outcome = run(screening_engine, screening_validator, payload)
        assert len(outcome.matched) == 11
        names = matched_names(outcome)
        assert "招商银行" not in names  # 负债率 90.2
        assert "贵州茅台" in names  # 负债率 20.5

    def test_not_inside_and(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        payload = rule(
            cond("roe", ">=", 15),
            group(cond("debt_ratio", ">", 70), logic="not"),
        )
        outcome = run(screening_engine, screening_validator, payload)
        names = matched_names(outcome)
        assert "招商银行" not in names  # ROE 达标但负债率 > 70
        assert "贵州茅台" in names


class TestResultBoundaries:
    """无结果与全部通过。"""

    def test_no_result(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        outcome = run(screening_engine, screening_validator, rule(cond("roe", ">=", 100)))
        assert outcome.matched == ()
        assert len(outcome.failed) == 16

    def test_all_pass(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        outcome = run(screening_engine, screening_validator, rule(cond("debt_ratio", "<=", 100)))
        assert len(outcome.matched) == 16
        assert outcome.failed == ()

    def test_conflicting_conditions_yield_nothing(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        outcome = run(
            screening_engine,
            screening_validator,
            rule(cond("roe", ">=", 15), cond("roe", "<=", 5)),
        )
        assert outcome.matched == ()


class TestExplainability:
    """可解释性：不返回简单的 true/false。"""

    def test_passed_and_failed_rules(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        """对齐需求里的示例：贵州茅台 4 条条件中 3 条通过、1 条不通过。"""
        payload = rule(
            cond("roe", ">=", 15),
            cond("pe", "<=", 30),
            cond("net_profit_growth", ">", 10),
            cond("pb", "<=", 4),
        )
        evaluation = evaluate(screening_engine, screening_validator, payload, "600519")

        assert evaluation.passed is False
        assert len(evaluation.passed_rules) == 3
        assert len(evaluation.failed_rules) == 1
        assert evaluation.failed_rules[0] == "市净率 <= 4倍"

    def test_conditions_include_actual_values(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        evaluation = evaluate(
            screening_engine, screening_validator, rule(cond("roe", ">=", 15)), "600519"
        )
        [outcome] = evaluation.outcomes
        assert outcome.actual == 34.2
        assert outcome.expected == 15
        assert outcome.passed is True
        assert outcome.label == "净资产收益率 >= 15%"

    def test_or_failed_leaf_does_not_eliminate(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        """OR 结构下，某条叶子 failed 不代表股票被淘汰。"""
        payload = rule(
            cond("roe", ">=", 15),
            group(cond("pe", "<=", 30), cond("pb", "<=", 4), logic="or"),
        )
        evaluation = evaluate(screening_engine, screening_validator, payload, "600519")

        assert evaluation.passed is True
        assert "市净率 <= 4倍" in evaluation.failed_rules
        assert "市盈率 <= 30倍" in evaluation.passed_rules

    def test_missing_metric_fails_with_null_actual(self) -> None:
        """指标缺失时判定为不满足，同时 actual 为 null，便于区分「没数据」与「不达标」。"""
        target = ScreeningTarget(
            symbol="000001",
            name="缺少指标样例",
            market=Market.CN,
            exchange=Exchange.SZSE,
            metrics={},
        )
        engine = ScreeningEngine([target])
        report, parsed = ScreeningValidator().inspect(rule(cond("roe", ">=", 15)))
        assert report.valid is True and parsed is not None

        outcome = engine.run(parsed)
        assert outcome.matched == ()
        [evaluation] = outcome.failed
        [condition] = evaluation.outcomes
        assert condition.actual is None
        assert condition.passed is False

    def test_rule_statistics(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        outcome = run(
            screening_engine,
            screening_validator,
            rule(cond("roe", ">=", 15), cond("pe", "<=", 30)),
        )
        stats = {item.label: item for item in outcome.rule_statistics}
        assert stats["净资产收益率 >= 15%"].passed_count == 9
        assert stats["净资产收益率 >= 15%"].failed_count == 7
        assert stats["市盈率 <= 30倍"].passed_count == 12
        assert stats["市盈率 <= 30倍"].failed_count == 4
        # 统计顺序跟随条件在规则树中的顺序
        assert [item.label for item in outcome.rule_statistics] == [
            "净资产收益率 >= 15%",
            "市盈率 <= 30倍",
        ]


class TestRunOptions:
    """limit / market / include_failed。"""

    def test_limit_only_caps_matched(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        _, parsed = screening_validator.inspect(rule(cond("roe", ">=", 15)))
        assert parsed is not None

        outcome = screening_engine.run(parsed, limit=2)
        assert len(outcome.matched) == 2
        assert len(outcome.failed) == 7
        # matched_total 必须反映真实总数，不能因为 limit 而缩水
        assert outcome.matched_total == 9

    def test_market_filter(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        _, parsed = screening_validator.inspect(rule(cond("debt_ratio", "<=", 100)))
        assert parsed is not None

        outcome = screening_engine.run(parsed, market=Market.CN)
        assert outcome.universe_size == 16

    def test_include_failed_false(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        _, parsed = screening_validator.inspect(rule(cond("roe", ">=", 100)))
        assert parsed is not None

        outcome = screening_engine.run(parsed, include_failed=False)
        assert outcome.matched == ()
        assert outcome.failed == ()
        # 统计仍然基于完整股票池
        assert outcome.rule_statistics[0].failed_count == 16

    def test_deterministic(
        self, screening_engine: ScreeningEngine, screening_validator: ScreeningValidator
    ) -> None:
        payload = rule(cond("roe", ">=", 15), cond("pe", "<=", 30))
        first = matched_names(run(screening_engine, screening_validator, payload))
        for _ in range(5):
            assert matched_names(run(screening_engine, screening_validator, payload)) == first
