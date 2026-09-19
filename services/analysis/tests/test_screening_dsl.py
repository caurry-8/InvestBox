"""Screening DSL 解析与校验测试。

覆盖需求里列出的全部校验场景：非法字段、非法 operator、缺少 value、
空条件、结构问题、取值范围、以及「技术条件暂时无法执行」。
"""

from __future__ import annotations

from app.domain.stock import Exchange, Market
from app.screening import codes
from app.screening.domain.operators import Operator
from app.screening.domain.rules import (
    Condition,
    ConditionGroup,
    LogicOperator,
    format_condition_label,
)
from app.screening.dsl import MAX_CONDITIONS, MAX_DEPTH
from app.screening.engine import ScreeningEngine
from app.screening.models import ScreeningTarget, ValidationReport
from app.screening.validator import ScreeningValidator
from tests.helpers import cond, field_ref, group, rule


def codes_of(report: ValidationReport) -> list[str]:
    return [issue.code for issue in report.errors]


class TestStructuralValidation:
    """结构与逻辑组合校验。"""

    def test_minimal_rule_is_valid(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate(rule(cond("roe", ">=", 15)))
        assert report.valid is True
        assert report.errors == ()

    def test_empty_conditions(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate({"conditions": []})
        assert report.valid is False
        assert codes_of(report) == [codes.CODE_EMPTY_CONDITIONS]

    def test_missing_conditions_key(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate({})
        assert report.valid is False
        assert codes.CODE_EMPTY_CONDITIONS in codes_of(report)

    def test_conditions_must_be_array(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate({"conditions": {"field": "roe"}})
        assert report.valid is False
        assert codes.CODE_INVALID_STRUCTURE in codes_of(report)

    def test_nested_empty_group(self, screening_validator: ScreeningValidator) -> None:
        payload = rule(cond("roe", ">=", 15), {"logic": "or", "conditions": []})
        report = screening_validator.validate(payload)
        assert report.valid is False
        assert codes.CODE_EMPTY_CONDITIONS in codes_of(report)

    def test_invalid_logic(self, screening_validator: ScreeningValidator) -> None:
        payload = {"logic": "xor", "conditions": [cond("roe", ">=", 15)]}
        report = screening_validator.validate(payload)
        assert report.valid is False
        assert codes.CODE_INVALID_LOGIC in codes_of(report)

    def test_not_requires_exactly_one_child(self, screening_validator: ScreeningValidator) -> None:
        two_children = {"logic": "not", "conditions": [cond("roe", ">=", 15), cond("pe", "<=", 30)]}
        report = screening_validator.validate(two_children)
        assert report.valid is False
        assert codes.CODE_NOT_ARITY in codes_of(report)

        single_child = {"logic": "not", "conditions": [cond("debt_ratio", ">", 70)]}
        assert screening_validator.validate(single_child).valid is True

    def test_node_is_neither_condition_nor_group(
        self, screening_validator: ScreeningValidator
    ) -> None:
        report = screening_validator.validate({"conditions": [{"foo": "bar"}]})
        assert report.valid is False
        assert codes.CODE_INVALID_STRUCTURE in codes_of(report)

    def test_condition_item_must_be_object(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate({"conditions": ["roe >= 15"]})
        assert report.valid is False
        assert codes.CODE_INVALID_STRUCTURE in codes_of(report)

    def test_root_must_be_object(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate(["roe >= 15"])  # type: ignore[arg-type]
        assert report.valid is False
        assert codes.CODE_INVALID_STRUCTURE in codes_of(report)

    def test_too_many_conditions(self, screening_validator: ScreeningValidator) -> None:
        payload = rule(*[cond("roe", ">=", 1) for _ in range(MAX_CONDITIONS + 1)])
        report = screening_validator.validate(payload)
        assert report.valid is False
        assert codes.CODE_TOO_MANY_CONDITIONS in codes_of(report)

    def test_too_deep(self, screening_validator: ScreeningValidator) -> None:
        node: dict[str, object] = cond("roe", ">=", 15)
        for _ in range(MAX_DEPTH):
            node = group(node)
        report = screening_validator.validate(node)
        assert report.valid is False
        assert codes.CODE_TOO_DEEP in codes_of(report)


class TestFieldAndOperatorValidation:
    """字段、operator 与取值校验。"""

    def test_unknown_field(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate(rule(cond("market_share", ">=", 10)))
        assert report.valid is False
        assert codes.CODE_UNKNOWN_FIELD in codes_of(report)

    def test_unknown_operator(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate(rule(cond("roe", "~=", 15)))
        assert report.valid is False
        assert codes.CODE_UNKNOWN_OPERATOR in codes_of(report)

    def test_operator_not_allowed_for_field(self, screening_validator: ScreeningValidator) -> None:
        # 数值字段不支持趋势类 operator
        report = screening_validator.validate(rule(cond("roe", "rising", "x")))
        assert report.valid is False
        assert codes.CODE_OPERATOR_NOT_ALLOWED in codes_of(report)

    def test_missing_value(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate(rule(cond("roe", ">=")))
        assert report.valid is False
        assert codes.CODE_MISSING_VALUE in codes_of(report)

    def test_invalid_value_type(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate(rule(cond("roe", ">=", "很高")))
        assert report.valid is False
        assert codes.CODE_INVALID_VALUE_TYPE in codes_of(report)

    def test_boolean_is_not_a_number(self, screening_validator: ScreeningValidator) -> None:
        # JSON 里的 true 不能被当成 1
        report = screening_validator.validate(rule(cond("roe", ">=", True)))
        assert report.valid is False
        assert codes.CODE_INVALID_VALUE_TYPE in codes_of(report)

    def test_value_out_of_range(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate(rule(cond("debt_ratio", "<=", 200)))
        assert report.valid is False
        assert codes.CODE_VALUE_OUT_OF_RANGE in codes_of(report)

    def test_between_requires_two_bounds(self, screening_validator: ScreeningValidator) -> None:
        assert codes.CODE_MISSING_VALUE in codes_of(
            screening_validator.validate(rule(cond("roe", "between")))
        )
        assert codes.CODE_INVALID_RANGE in codes_of(
            screening_validator.validate(rule(cond("roe", "between", 15)))
        )
        assert codes.CODE_INVALID_RANGE in codes_of(
            screening_validator.validate(rule(cond("roe", "between", [20, 10])))
        )
        assert codes.CODE_INVALID_VALUE_TYPE in codes_of(
            screening_validator.validate(rule(cond("roe", "between", ["a", "b"])))
        )

    def test_between_valid(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate(rule(cond("roe", "between", [15, 40])))
        assert report.valid is True

    def test_enum_value_not_allowed(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate(rule(cond("macd", "=", "silver_cross")))
        assert report.valid is False
        assert codes.CODE_VALUE_NOT_ALLOWED in codes_of(report)

    def test_state_only_field_rejects_numeric_comparison(
        self, screening_validator: ScreeningValidator
    ) -> None:
        """趋势字段只表达状态，不接受数值比较。"""
        report = screening_validator.validate(rule(cond("roe_trend", "=", 1.5)))
        assert report.valid is False
        assert codes.CODE_INVALID_VALUE_TYPE in codes_of(report)

    def test_enum_capable_field_accepts_both_forms(
        self, screening_validator: ScreeningValidator
    ) -> None:
        """MACD 同时支持枚举取值与数值比较，两种写法语法上都应通过。"""
        enum_form = screening_validator.validate(rule(cond("macd", "=", "golden_cross")))
        assert codes.CODE_VALUE_NOT_ALLOWED not in codes_of(enum_form)
        assert codes.CODE_INVALID_VALUE_TYPE not in codes_of(enum_form)

        numeric_form = screening_validator.validate(rule(cond("macd", ">", 0)))
        assert codes.CODE_INVALID_VALUE_TYPE not in codes_of(numeric_form)
        assert codes.CODE_OPERATOR_NOT_ALLOWED not in codes_of(numeric_form)
        # 语法合法，但技术指标算法未实现，因此仍是不可执行
        assert codes.CODE_UNSUPPORTED_CONDITION in codes_of(numeric_form)

    def test_above_below_are_usable(self, screening_validator: ScreeningValidator) -> None:
        """above / below 是 > / < 的同义写法，必须真的有字段能用，而不是死配置。"""
        for operator in ("above", "below"):
            report = screening_validator.validate(rule(cond("pe", operator, 30)))
            assert report.valid is True, operator

    def test_above_on_technical_field(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate(rule(cond("ma20", "above", 10)))
        assert codes.CODE_OPERATOR_NOT_ALLOWED not in codes_of(report)
        assert codes.CODE_UNSUPPORTED_CONDITION in codes_of(report)

    def test_unsupported_market(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate(
            {"market": "US", "conditions": [cond("roe", ">=", 15)]}
        )
        assert report.valid is False
        assert codes.CODE_UNSUPPORTED_MARKET in codes_of(report)


class TestExecutability:
    """趋势 / 技术字段：语法合法，但当前阶段不可执行。"""

    def test_technical_field_reports_unsupported(
        self, screening_validator: ScreeningValidator
    ) -> None:
        report = screening_validator.validate(rule(cond("ma20", ">", 10)))
        assert report.valid is False

        errors = report.errors
        assert len(errors) == 1
        assert errors[0].code == codes.CODE_UNSUPPORTED_CONDITION
        # 报错信息要说清「为什么不能执行」，而不是笼统的「字段非法」
        assert "尚未实现" in errors[0].message
        assert errors[0].field == "ma20"

    def test_technical_enum_operator_is_recognized(
        self, screening_validator: ScreeningValidator
    ) -> None:
        # 先判可执行性，所以这里报的是 UNSUPPORTED 而不是取值错误
        report = screening_validator.validate(rule(cond("macd", "=", "golden_cross")))
        assert codes.CODE_UNSUPPORTED_CONDITION in codes_of(report)

    def test_trend_field_reports_unsupported(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate(rule(cond("net_profit_trend", "=", "rising")))
        assert report.valid is False
        assert codes.CODE_UNSUPPORTED_CONDITION in codes_of(report)

    def test_unknown_field_is_not_reported_as_unsupported(
        self, screening_validator: ScreeningValidator
    ) -> None:
        # 「字段不存在」和「字段存在但不可执行」必须是两种不同的错误
        report = screening_validator.validate(rule(cond("k线金叉", "=", "yes")))
        assert codes.CODE_UNKNOWN_FIELD in codes_of(report)
        assert codes.CODE_UNSUPPORTED_CONDITION not in codes_of(report)


class TestFieldReference:
    """字段间比较（`MA20 > MA60`）。"""

    def test_technical_field_comparison_is_expressible(
        self, screening_validator: ScreeningValidator
    ) -> None:
        """需求里给出的 MA20 > MA60 必须能被表达出来。"""
        report = screening_validator.validate(rule(cond("ma20", ">", field_ref("ma60"))))

        # 语法完整，只是技术指标算法尚未实现
        assert codes_of(report) == [codes.CODE_UNSUPPORTED_CONDITION]
        assert report.normalized_rule is None

    def test_label_renders_referenced_field(self, screening_validator: ScreeningValidator) -> None:
        assert format_condition_label("ma20", Operator.GT, {"field_ref": "ma60"}) == "MA20 > MA60"

    def test_unknown_referenced_field(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate(rule(cond("ma20", ">", field_ref("ma999"))))
        assert codes.CODE_UNKNOWN_FIELD in codes_of(report)

    def test_malformed_reference(self, screening_validator: ScreeningValidator) -> None:
        for value in ({"field_ref": ""}, {"field_ref": 123}, {"ref": "ma60"}):
            report = screening_validator.validate(rule(cond("ma20", ">", value)))
            assert codes.CODE_INVALID_VALUE_TYPE in codes_of(report), value

    def test_between_not_allowed_with_reference(
        self, screening_validator: ScreeningValidator
    ) -> None:
        report = screening_validator.validate(rule(cond("ma20", "between", field_ref("ma60"))))
        assert codes.CODE_OPERATOR_NOT_ALLOWED in codes_of(report)

    def test_reference_to_state_only_field_rejected(
        self, screening_validator: ScreeningValidator
    ) -> None:
        report = screening_validator.validate(rule(cond("ma20", ">", field_ref("roe_trend"))))
        assert codes.CODE_INVALID_VALUE_TYPE in codes_of(report)

    def test_engine_never_evaluates_field_reference(self) -> None:
        """字段引用条件目前都落在不可执行字段上，引擎遇到时应判定为不满足而不是报错。"""
        target = ScreeningTarget(
            symbol="600519",
            name="样例",
            market=Market.CN,
            exchange=Exchange.SSE,
            metrics={"ma20": 100.0, "ma60": 90.0},
        )
        rule_node = ConditionGroup(
            logic=LogicOperator.AND,
            conditions=(
                Condition(field="ma20", operator=Operator.GT, value={"field_ref": "ma60"}),
            ),
            path="",
        )

        outcome = ScreeningEngine([target]).run(rule_node)
        assert outcome.matched == ()
        [evaluation] = outcome.failed
        assert evaluation.outcomes[0].passed is False
        # 实际值仍能取到，便于排查
        assert evaluation.outcomes[0].actual == 100.0


class TestNormalization:
    """规范化输出与提示。"""

    def test_default_logic_is_and(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate(
            {"conditions": [cond("roe", ">=", 15), cond("pe", "<=", 30)]}
        )
        assert report.valid is True
        assert report.normalized_rule is not None
        assert report.normalized_rule["logic"] == "and"

    def test_normalized_rule_only_when_valid(self, screening_validator: ScreeningValidator) -> None:
        assert screening_validator.validate({"conditions": []}).normalized_rule is None

        valid = screening_validator.validate(rule(cond("roe", ">=", 15)))
        assert valid.normalized_rule == {
            "logic": "and",
            "conditions": [{"field": "roe", "operator": ">=", "value": 15}],
        }

    def test_paths_are_filled(self, screening_validator: ScreeningValidator) -> None:
        payload = rule(
            cond("roe", ">=", 15),
            group(cond("pe", "<=", 30), cond("pb", "<=", 4), logic="or"),
        )
        report = screening_validator.validate(payload)
        assert report.valid is True
        assert report.condition_count == 3
        assert report.max_depth == 3

    def test_nested_issue_reports_path(self, screening_validator: ScreeningValidator) -> None:
        payload = rule(cond("roe", ">=", 15), group(cond("pe", "<="), logic="or"))
        report = screening_validator.validate(payload)
        assert report.valid is False
        assert report.errors[0].path == "conditions[1].conditions[0]"

    def test_referenced_fields(self, screening_validator: ScreeningValidator) -> None:
        payload = rule(cond("roe", ">=", 15), cond("pe", "<=", 30))
        assert screening_validator.validate(payload).referenced_fields == ("pe", "roe")

    def test_extra_value_produces_warning(self, screening_validator: ScreeningValidator) -> None:
        payload = rule(cond("net_profit_trend", "rising", "ignored"))
        report = screening_validator.validate(payload)
        assert [issue.code for issue in report.warnings] == [codes.CODE_EXTRA_VALUE]
