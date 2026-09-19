"""Screening DSL 解析与校验测试。

覆盖需求里列出的全部校验场景：非法字段、非法 operator、缺少 value、
空条件、结构问题、取值范围、以及「技术条件暂时无法执行」。
"""

from __future__ import annotations

from app.screening import codes
from app.screening.dsl import MAX_CONDITIONS, MAX_DEPTH
from app.screening.models import ValidationReport
from app.screening.validator import ScreeningValidator
from tests.helpers import cond, group, rule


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

    def test_enum_field_rejects_number(self, screening_validator: ScreeningValidator) -> None:
        report = screening_validator.validate(rule(cond("macd", "=", 1.5)))
        assert report.valid is False
        assert codes.CODE_INVALID_VALUE_TYPE in codes_of(report)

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
