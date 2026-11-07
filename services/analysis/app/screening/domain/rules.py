"""筛选规则模型（Screening DSL）。

DSL 是**递归**的：一个节点要么是条件（叶子），要么是逻辑组。

```text
rule      := condition | group
condition := { field, operator, value }
group     := { logic: "and" | "or" | "not", conditions: [rule, ...] }
```

顶层请求体本身就是一个 group，`logic` 可以省略（默认 `and`），
所以下面这种写法是合法的：

```json
{ "market": "CN", "conditions": [ { "field": "roe", "operator": ">=", "value": 15 } ] }
```

条件不是写死的 if/else，而是「字段 × 比较符 × 值」的通用组合：
新增字段只需在 `fields.py` 注册，执行器不需要改动。
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from app._compat import StrEnum
from app.screening.domain.fields import get_field
from app.screening.domain.operators import (
    CONSECUTIVE_OPERATORS,
    CROSS_OPERATORS,
    OPERATOR_LABELS,
    Operator,
)

__all__ = [
    "FIELD_REF_KEY",
    "Condition",
    "ConditionGroup",
    "LogicOperator",
    "RuleNode",
    "count_conditions",
    "format_condition_label",
    "is_field_reference",
    "iter_conditions",
    "field_reference_name",
    "moving_average_cross_key",
    "required_value_fields",
    "rule_depth",
]

#: 字段间比较时 value 的写法：`{ "field_ref": "ma60" }` 表示「与 ma60 的值比较」
FIELD_REF_KEY = "field_ref"
MAX_LOOKBACK_DAYS = 20


def is_field_reference(value: object) -> bool:
    """判断 value 是否为字段引用。"""
    return isinstance(value, dict) and FIELD_REF_KEY in value


def field_reference_name(value: object) -> str | None:
    """取出字段引用指向的字段名；不是合法引用时返回 None。"""
    if not isinstance(value, dict):
        return None
    raw = value.get(FIELD_REF_KEY)
    if not isinstance(raw, str) or not raw.strip():
        return None
    return raw.strip()


def moving_average_cross_key(left: str, right: str) -> str:
    """均线关系在内部快照中的键，不是对外筛选字段。"""
    return f"_cross_{left}_{right}"


def is_cross_event(condition: Condition) -> bool:
    return condition.operator in CROSS_OPERATORS or (
        condition.field == "macd_signal" and condition.operator is Operator.EQ
        and condition.value in ("golden_cross", "death_cross")
    )


def consecutive_value_key(condition: Condition) -> str:
    reference = field_reference_name(condition.value)
    return (f"_consecutive_{condition.field}_{reference}_{condition.operator.value}_"
            f"{condition.consecutive_days or 3}")


def consecutive_coverage_key(condition: Condition) -> str:
    return f"{consecutive_value_key(condition)}_complete"


def event_value_key(condition: Condition) -> str:
    """单日沿用旧快照；多日按方向保存，窗口可同时出现两种交叉。"""
    reference = field_reference_name(condition.value)
    base = (moving_average_cross_key(condition.field, reference or "")
            if condition.operator in CROSS_OPERATORS else "macd_signal")
    days = condition.lookback_days or 1
    if days == 1:
        return base
    direction = condition.operator.value if reference else condition.value
    return f"{base}_{direction}_{days}"


def event_coverage_key(condition: Condition) -> str:
    key = event_value_key(condition)
    return f"{key}_complete" if (condition.lookback_days or 1) > 1 else key


def required_value_fields(rule: RuleNode) -> tuple[str, ...]:
    """取值完整性检查还必须包含交叉的前一天，不能只检查当日均线。"""
    names: set[str] = set()
    for condition in iter_conditions(rule):
        reference = field_reference_name(condition.value)
        if condition.operator in CONSECUTIVE_OPERATORS:
            names.add(consecutive_coverage_key(condition))
        elif is_cross_event(condition):
            names.add(event_coverage_key(condition))
        else:
            names.add(condition.field)
            if reference:
                names.add(reference)
    return tuple(sorted(names))


class LogicOperator(StrEnum):
    """逻辑连接符。"""

    AND = "and"
    OR = "or"
    NOT = "not"


def format_condition_label(field_name: str, operator: Operator, value: object) -> str:
    """把条件渲染成人类可读文本，例如 `ROE >= 15%` 或 `MA20 > MA60`。"""
    definition = get_field(field_name)
    label = definition.label if definition else field_name
    unit = definition.unit if definition else ""

    if operator is Operator.BETWEEN and isinstance(value, (list, tuple)) and len(value) == 2:
        return f"{label} 介于 {value[0]} 与 {value[1]} 之间"

    if operator in (Operator.RISING, Operator.FALLING, Operator.STABLE):
        return f"{label} {OPERATOR_LABELS[operator]}"

    reference = field_reference_name(value)
    if reference is not None:
        referenced = get_field(reference)
        other = referenced.label if referenced else reference
        if operator in CROSS_OPERATORS | CONSECUTIVE_OPERATORS:
            return f"{label} {OPERATOR_LABELS[operator]} {other}"
        return f"{label} {operator.value} {other}"

    text = f"{label} {operator.value} {value}"
    if field_name == "board":
        from app.screening.boards import BOARD_LABELS

        return f"{label}：{BOARD_LABELS.get(str(value), str(value))}"
    return f"{text}{unit}" if unit else text


@dataclass(frozen=True, slots=True)
class Condition:
    """叶子条件：字段 + 比较符 + 值。"""

    field: str
    operator: Operator
    value: object = None
    #: 在规则树中的位置（例如 `conditions[0].conditions[1]`），规范化阶段填充
    path: str = ""
    #: 仅交叉事件可用；None 保留旧规则的序列化形态。
    lookback_days: int | None = None
    #: 连续状态独立参数；省略时为 3，不复用交叉窗口。
    consecutive_days: int | None = None

    @property
    def label(self) -> str:
        """人类可读的条件描述。"""
        label = format_condition_label(self.field, self.operator, self.value)
        if self.operator in CONSECUTIVE_OPERATORS:
            return f"连续 {self.consecutive_days or 3} 个有效交易日：{label}"
        return f"最近 {self.lookback_days} 个有效交易日内：{label}" if (
            self.lookback_days and self.lookback_days > 1
        ) else label

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "field": self.field,
            "operator": self.operator.value,
        }
        if self.value is not None:
            payload["value"] = self.value
        if self.lookback_days is not None:
            payload["lookback_days"] = self.lookback_days
        if self.consecutive_days is not None:
            payload["consecutive_days"] = self.consecutive_days
        return payload


@dataclass(frozen=True, slots=True)
class ConditionGroup:
    """逻辑组：对若干子节点做 AND / OR / NOT。"""

    logic: LogicOperator
    conditions: tuple[RuleNode, ...] = ()
    #: 在规则树中的位置
    path: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "logic": self.logic.value,
            "conditions": [node.to_dict() for node in self.conditions],
        }


#: 规则树节点：叶子条件或逻辑组
RuleNode = Condition | ConditionGroup


def iter_conditions(node: RuleNode) -> Iterator[Condition]:
    """深度优先遍历规则树，产出所有叶子条件。"""
    if isinstance(node, Condition):
        yield node
        return

    for child in node.conditions:
        yield from iter_conditions(child)


def count_conditions(node: RuleNode) -> int:
    """规则树中叶子条件的数量。"""
    return sum(1 for _ in iter_conditions(node))


def rule_depth(node: RuleNode) -> int:
    """规则树的深度：叶子为 1，每嵌套一层 +1。"""
    if isinstance(node, Condition):
        return 1
    if isinstance(node, ConditionGroup):
        if not node.conditions:
            return 1
        return 1 + max(rule_depth(child) for child in node.conditions)
    return 0
