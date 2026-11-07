"""ScreeningValidator：筛选规则校验器。

逐条对应需求里的校验点：

- field 是否存在
- operator 是否适用于该 field
- value 类型是否正确
- 数值范围是否合法
- AND / OR / NOT 结构是否合法（结构由 `dsl.py` 解析，这里汇总）
- 是否存在空条件
- 是否存在无法执行的技术条件 → 以 `UNSUPPORTED_CONDITION` 明确说明原因

原则：**非法规则必须返回明确错误**，而不是一句笼统的「规则非法」。
每个错误都带 `code` + `path` + 可读 `message`，前端可以直接定位到具体条件行。
"""

from __future__ import annotations

from app.domain.stock import ENABLED_MARKETS, Market
from app.screening import codes
from app.screening.domain.fields import (
    FieldDefinition,
    consecutive_reference_fields,
    cross_reference_fields,
    get_field,
)
from app.screening.domain.operators import CONSECUTIVE_OPERATORS, CROSS_OPERATORS, Operator
from app.screening.domain.rules import (
    MAX_LOOKBACK_DAYS,
    Condition,
    RuleNode,
    count_conditions,
    field_reference_name,
    is_cross_event,
    is_field_reference,
    iter_conditions,
    rule_depth,
)
from app.screening.dsl import parse_rule
from app.screening.models import RuleIssue, ValidationReport

__all__ = ["DEFAULT_MARKET", "ScreeningValidator"]

#: 未显式指定市场时的默认值
DEFAULT_MARKET = Market.CN

#: 不需要 value 的 operator
_NO_VALUE_OPERATORS: frozenset[Operator] = frozenset(
    {Operator.RISING, Operator.FALLING, Operator.STABLE}
)

#: 允许与「另一个字段」比较的 operator（例如 MA20 > MA60）。
#: BETWEEN 不在此列：区间语义需要两个端点，用字段引用会变得含糊。
_FIELD_REF_OPERATORS: frozenset[Operator] = frozenset(
    {
        Operator.GT,
        Operator.GTE,
        Operator.LT,
        Operator.LTE,
        Operator.EQ,
        Operator.ABOVE,
        Operator.BELOW,
    }
)


def _is_number(value: object) -> bool:
    """判断是否为数值。

    注意：Python 里 `True` 是 `int` 的实例，必须单独排除，
    否则 JSON 里的 `true` 会被当成 1 参与筛选。
    """
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class ScreeningValidator:
    """校验规则树，返回结构化报告。"""

    def validate(self, payload: object, *, market: str | None = None) -> ValidationReport:
        """校验规则树，返回结构化报告。"""
        report, _ = self.inspect(payload, market=market)
        return report

    def inspect(
        self, payload: object, *, market: str | None = None
    ) -> tuple[ValidationReport, RuleNode | None]:
        """校验并同时返回解析出的规则树。

        `/screening/run` 需要规则树本体，这里一次解析完成，
        避免「先校验、再解析」两次解析可能出现的不一致。
        校验不通过时第二个返回值为 None。
        """
        errors: list[RuleIssue] = []
        warnings: list[RuleIssue] = []

        _, market_issues = self.resolve_market(payload, market)
        errors.extend(market_issues)

        parsed = parse_rule(payload)
        errors.extend(parsed.issues)

        if parsed.rule is not None:
            errors.extend(self._validate_conditions(parsed.rule))
            referenced = tuple(
                sorted({
                    name
                    for condition in iter_conditions(parsed.rule)
                    for name in (
                        condition.field,
                        field_reference_name(condition.value)
                        if condition.operator in CROSS_OPERATORS | CONSECUTIVE_OPERATORS else None,
                    )
                    if name is not None
                })
            )
            condition_count = count_conditions(parsed.rule)
            max_depth = rule_depth(parsed.rule)
        else:
            referenced = ()
            condition_count = 0
            max_depth = 0

        warnings.extend(self._collect_warnings(parsed.rule))

        valid = not errors and parsed.rule is not None

        report = ValidationReport(
            valid=valid,
            errors=tuple(errors),
            warnings=tuple(warnings),
            normalized_rule=parsed.rule.to_dict() if valid and parsed.rule is not None else None,
            referenced_fields=referenced,
            condition_count=condition_count,
            max_depth=max_depth,
        )
        return report, (parsed.rule if valid else None)

    # ------------------------------------------------------------ 市场

    def resolve_market(
        self, payload: object, market: str | None = None
    ) -> tuple[Market | None, list[RuleIssue]]:
        """解析目标市场，返回 (市场, 问题列表)。"""
        raw = market
        if raw is None and isinstance(payload, dict):
            raw_value = payload.get("market")
            raw = raw_value if isinstance(raw_value, str) else None

        if raw is None or not raw.strip():
            return DEFAULT_MARKET, []

        try:
            resolved = Market(raw.strip().upper())
        except ValueError:
            return None, [
                RuleIssue(
                    codes.CODE_UNSUPPORTED_MARKET,
                    f"未知市场 {raw!r}，当前支持：{sorted(m.value for m in ENABLED_MARKETS)}。",
                    "",
                )
            ]

        if resolved not in ENABLED_MARKETS:
            return None, [
                RuleIssue(
                    codes.CODE_UNSUPPORTED_MARKET,
                    f"市场 {resolved.value} 尚未启用，当前仅支持 A 股（CN）。",
                    "",
                )
            ]

        return resolved, []

    # ------------------------------------------------------------ 条件

    def _validate_conditions(self, node: RuleNode) -> list[RuleIssue]:
        issues: list[RuleIssue] = []
        for condition in iter_conditions(node):
            issues.extend(self._validate_condition(condition))
        return issues

    def _validate_condition(self, condition: Condition) -> list[RuleIssue]:
        definition = get_field(condition.field)
        if definition is None:
            return [
                RuleIssue(
                    codes.CODE_UNKNOWN_FIELD,
                    f"未知字段 {condition.field!r}，可用字段见 /screening/fields。",
                    condition.path,
                    field=condition.field,
                )
            ]

        if condition.operator not in definition.operators:
            allowed = "、".join(sorted(op.value for op in definition.operators))
            return [
                RuleIssue(
                    codes.CODE_OPERATOR_NOT_ALLOWED,
                    f"{definition.label} 不支持 operator {condition.operator.value!r}，"
                    f"可用：{allowed}。",
                    condition.path,
                    field=condition.field,
                    operator=condition.operator.value,
                )
            ]

        issues = self._validate_value(condition, definition)
        if condition.lookback_days is not None and (
            not 1 <= condition.lookback_days <= MAX_LOOKBACK_DAYS
            or not is_cross_event(condition)
        ):
            issues.append(RuleIssue(
                codes.CODE_INVALID_VALUE_TYPE,
                "最近 N 日仅适用于交叉事件，N 必须是 1-20 的整数。",
                condition.path, field=condition.field,
            ))

        if condition.consecutive_days is not None and (
            not 1 <= condition.consecutive_days <= MAX_LOOKBACK_DAYS
            or condition.operator not in CONSECUTIVE_OPERATORS
        ):
            issues.append(RuleIssue(
                codes.CODE_INVALID_VALUE_TYPE,
                "连续天数仅适用于连续状态条件，必须是 1-20 的整数。",
                condition.path, field=condition.field,
            ))

        # 语法合法但当前阶段无法执行（趋势 / 技术指标）
        if not definition.executable and not issues:
            issues.append(
                RuleIssue(
                    codes.CODE_UNSUPPORTED_CONDITION,
                    definition.unsupported_reason,
                    condition.path,
                    field=condition.field,
                    operator=condition.operator.value,
                )
            )

        return issues

    def _validate_value(self, condition: Condition, definition: FieldDefinition) -> list[RuleIssue]:
        operator = condition.operator
        value = condition.value

        if operator in _NO_VALUE_OPERATORS:
            return []

        if operator in CONSECUTIVE_OPERATORS:
            reference = field_reference_name(value)
            if (reference not in consecutive_reference_fields(condition.field)
                    or not isinstance(value, dict) or set(value) != {"field_ref"}):
                return [RuleIssue(
                    codes.CODE_INVALID_VALUE_TYPE, "该指标不支持所选连续状态比较对象。",
                    condition.path, field=definition.name, operator=operator.value,
                )]
            return []

        if operator in CROSS_OPERATORS:
            reference = field_reference_name(value)
            if (
                reference not in cross_reference_fields(condition.field, operator)
                or reference == condition.field
                or not isinstance(value, dict)
                or set(value) != {"field_ref"}
            ):
                return [RuleIssue(
                    codes.CODE_INVALID_VALUE_TYPE,
                    "该指标不支持所选交叉关系，请选择当前可用的比较对象。",
                    condition.path,
                    field=definition.name,
                    operator=operator.value,
                )]
            return []

        # 字段间比较，例如 { "field": "ma20", "operator": ">", "value": { "field_ref": "ma60" } }
        # 必须放在 BETWEEN 之前判断：否则字段引用会被当成区间端点而报出无关的区间错误。
        if is_field_reference(value):
            return self._validate_field_reference(condition, definition)

        if operator is Operator.BETWEEN:
            return self._validate_between(condition, definition)

        if isinstance(value, dict):
            return [
                RuleIssue(
                    codes.CODE_INVALID_VALUE_TYPE,
                    f"{definition.label} {operator.value} 的 value 只能是数值、"
                    f'枚举字符串或字段引用（形如 {{"field_ref": "字段名"}}），'
                    f"当前为 {value!r}。",
                    condition.path,
                    field=definition.name,
                    operator=operator.value,
                )
            ]

        if operator is Operator.EQ and isinstance(value, str):
            return self._validate_enum(condition, definition)

        if value is None:
            return [
                RuleIssue(
                    codes.CODE_MISSING_VALUE,
                    f"{definition.label} {operator.value} 缺少 value。",
                    condition.path,
                    field=definition.name,
                    operator=operator.value,
                )
            ]

        if not _is_number(value):
            return [
                RuleIssue(
                    codes.CODE_INVALID_VALUE_TYPE,
                    f"{definition.label} {operator.value} 的 value 必须是数值或字段引用，"
                    f"当前为 {value!r}。",
                    condition.path,
                    field=definition.name,
                    operator=operator.value,
                )
            ]

        # 只表达状态的字段（趋势）不接受数值比较，只能用 allowed_values 里的枚举值
        if not definition.numeric_comparable:
            allowed = "、".join(definition.allowed_values)
            return [
                RuleIssue(
                    codes.CODE_INVALID_VALUE_TYPE,
                    f"{definition.label} 只表达状态，取值只能是 {allowed}，不接受数值比较。",
                    condition.path,
                    field=definition.name,
                    operator=operator.value,
                )
            ]

        return self._validate_numeric_range(condition, definition, float(value))

    def _validate_field_reference(
        self, condition: Condition, definition: FieldDefinition
    ) -> list[RuleIssue]:
        """校验字段间比较（例如 `MA20 > MA60`）。"""
        if condition.operator not in _FIELD_REF_OPERATORS:
            return [
                RuleIssue(
                    codes.CODE_OPERATOR_NOT_ALLOWED,
                    f"{definition.label} 不支持与其它字段比较"
                    f"（operator {condition.operator.value!r}）。",
                    condition.path,
                    field=definition.name,
                    operator=condition.operator.value,
                )
            ]

        reference = field_reference_name(condition.value)
        if reference is None:
            return [
                RuleIssue(
                    codes.CODE_INVALID_VALUE_TYPE,
                    '字段引用必须形如 {"field_ref": "字段名"}。',
                    condition.path,
                    field=definition.name,
                    operator=condition.operator.value,
                )
            ]

        referenced = get_field(reference)
        if referenced is None:
            return [
                RuleIssue(
                    codes.CODE_UNKNOWN_FIELD,
                    f"字段引用指向了不存在的字段 {reference!r}。",
                    condition.path,
                    field=reference,
                    operator=condition.operator.value,
                )
            ]

        if not referenced.numeric_comparable:
            return [
                RuleIssue(
                    codes.CODE_INVALID_VALUE_TYPE,
                    f"{referenced.label} 只表达状态，不能参与数值比较。",
                    condition.path,
                    field=reference,
                    operator=condition.operator.value,
                )
            ]

        return []

    def _validate_enum(self, condition: Condition, definition: FieldDefinition) -> list[RuleIssue]:
        value = str(condition.value).strip()

        if not definition.allowed_values:
            return [
                RuleIssue(
                    codes.CODE_INVALID_VALUE_TYPE,
                    f"{definition.label} 不接受字符串取值，请使用数值。",
                    condition.path,
                    field=definition.name,
                    operator=condition.operator.value,
                )
            ]

        if value not in definition.allowed_values:
            allowed = "、".join(definition.allowed_values)
            return [
                RuleIssue(
                    codes.CODE_VALUE_NOT_ALLOWED,
                    f"{definition.label} 的取值只能是 {allowed}，当前为 {value!r}。",
                    condition.path,
                    field=definition.name,
                    operator=condition.operator.value,
                )
            ]

        return []

    def _validate_between(
        self, condition: Condition, definition: FieldDefinition
    ) -> list[RuleIssue]:
        value = condition.value

        if value is None:
            return [
                RuleIssue(
                    codes.CODE_MISSING_VALUE,
                    f"{definition.label} between 需要 [下界, 上界] 两个数值。",
                    condition.path,
                    field=definition.name,
                    operator=condition.operator.value,
                )
            ]

        if not isinstance(value, (list, tuple)) or len(value) != 2:
            return [
                RuleIssue(
                    codes.CODE_INVALID_RANGE,
                    f"{definition.label} between 的 value 必须是长度为 2 的数组，"
                    f"当前为 {value!r}。",
                    condition.path,
                    field=definition.name,
                    operator=condition.operator.value,
                )
            ]

        low, high = value
        if not _is_number(low) or not _is_number(high):
            return [
                RuleIssue(
                    codes.CODE_INVALID_VALUE_TYPE,
                    f"{definition.label} between 的两个端点都必须是数值，当前为 {value!r}。",
                    condition.path,
                    field=definition.name,
                    operator=condition.operator.value,
                )
            ]

        if float(low) > float(high):
            return [
                RuleIssue(
                    codes.CODE_INVALID_RANGE,
                    f"{definition.label} between 的下界 {low} 不能大于上界 {high}。",
                    condition.path,
                    field=definition.name,
                    operator=condition.operator.value,
                )
            ]

        issues = self._validate_numeric_range(condition, definition, float(low))
        issues.extend(self._validate_numeric_range(condition, definition, float(high)))
        return issues

    def _validate_numeric_range(
        self, condition: Condition, definition: FieldDefinition, value: float
    ) -> list[RuleIssue]:
        if definition.min_value is not None and value < definition.min_value:
            return [
                RuleIssue(
                    codes.CODE_VALUE_OUT_OF_RANGE,
                    f"{definition.label} 的最小合法值为 {definition.min_value}，当前为 {value}。",
                    condition.path,
                    field=definition.name,
                    operator=condition.operator.value,
                )
            ]

        if definition.max_value is not None and value > definition.max_value:
            return [
                RuleIssue(
                    codes.CODE_VALUE_OUT_OF_RANGE,
                    f"{definition.label} 的最大合法值为 {definition.max_value}，当前为 {value}。",
                    condition.path,
                    field=definition.name,
                    operator=condition.operator.value,
                )
            ]

        return []

    # ------------------------------------------------------------ 提示

    def _collect_warnings(self, node: RuleNode | None) -> list[RuleIssue]:
        if node is None:
            return []

        warnings: list[RuleIssue] = []
        for condition in iter_conditions(node):
            if condition.operator in _NO_VALUE_OPERATORS and condition.value is not None:
                warnings.append(
                    RuleIssue(
                        codes.CODE_EXTRA_VALUE,
                        f"{condition.label}：operator {condition.operator.value} "
                        f"不需要 value，已忽略所传的 {condition.value!r}。",
                        condition.path,
                        field=condition.field,
                        operator=condition.operator.value,
                    )
                )
        return warnings
