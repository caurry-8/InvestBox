"""筛选 operator 定义。

operator 分成三组：

- **数值比较**：`>` `>=` `<` `<=` `=` `between`
- **趋势判断**：`rising` `falling` `stable` `above` `below`
  （Phase 2A 只建立规则类型，不做真实趋势计算）
- **枚举相等**：`=`（用于 MACD 的 `golden_cross` / `dead_cross` 等取值）

这里只描述「operator 是什么、需要什么形态的值」，
「某个 operator 能否用在某个字段上」由 `fields.py` 的字段定义决定，
「值是否合法」由 `validator.py` 判断。
"""

from __future__ import annotations

from typing import Literal

from app._compat import StrEnum

__all__ = [
    "ENUM_OPERATORS",
    "CROSS_OPERATORS",
    "NUMERIC_OPERATORS",
    "OPERATOR_LABELS",
    "OPERATOR_REQUIREMENTS",
    "TREND_OPERATORS",
    "ValueKind",
    "Operator",
    "expected_value_kind",
    "parse_operator",
]


class Operator(StrEnum):
    """筛选条件支持的比较符。"""

    GT = ">"
    GTE = ">="
    LT = "<"
    LTE = "<="
    EQ = "="
    BETWEEN = "between"
    # 以下为趋势类型，Phase 2A 仅建立规则类型
    RISING = "rising"
    FALLING = "falling"
    STABLE = "stable"
    ABOVE = "above"
    BELOW = "below"
    CROSSES_ABOVE = "crosses_above"
    CROSSES_BELOW = "crosses_below"
    CONSECUTIVE_ABOVE = "consecutive_above"
    CONSECUTIVE_BELOW = "consecutive_below"


#: 值形态
#: - number: 单个数值
#: - range:  [min, max] 闭区间
#: - enum:   枚举字符串（取值必须在字段的 allowed_values 内）
#: - none:   不需要值
ValueKind = Literal["number", "range", "enum", "none", "field_ref"]

CONSECUTIVE_OPERATORS = frozenset({Operator.CONSECUTIVE_ABOVE, Operator.CONSECUTIVE_BELOW})

CROSS_OPERATORS = frozenset({Operator.CROSSES_ABOVE, Operator.CROSSES_BELOW})

#: 数值比较类 operator。
#: `above` / `below` 是 `>` / `<` 的同义写法（`pe above 30` ≡ `pe > 30`），
#: 保留它们是为了贴合自然语言表达习惯，不引入额外的数值语义。
NUMERIC_OPERATORS: frozenset[Operator] = frozenset(
    {
        Operator.GT,
        Operator.GTE,
        Operator.LT,
        Operator.LTE,
        Operator.EQ,
        Operator.BETWEEN,
        Operator.ABOVE,
        Operator.BELOW,
    }
)

#: 趋势类 operator。
#: 注意：这里**不含** `above` / `below` —— 趋势字段表达的是「状态」
#: （rising / falling / stable），量级比较交给数值字段用 above / below。
TREND_OPERATORS: frozenset[Operator] = frozenset(
    {
        Operator.EQ,
        Operator.RISING,
        Operator.FALLING,
        Operator.STABLE,
    }
)

#: 枚举相等类 operator
ENUM_OPERATORS: frozenset[Operator] = frozenset({Operator.EQ})

#: operator -> 中文说明，用于报错信息与前端展示
OPERATOR_LABELS: dict[Operator, str] = {
    Operator.GT: "大于",
    Operator.GTE: "大于等于",
    Operator.LT: "小于",
    Operator.LTE: "小于等于",
    Operator.EQ: "等于",
    Operator.BETWEEN: "介于（闭区间）",
    Operator.RISING: "处于上升趋势",
    Operator.FALLING: "处于下降趋势",
    Operator.STABLE: "保持稳定",
    Operator.ABOVE: "高于",
    Operator.BELOW: "低于",
    Operator.CROSSES_ABOVE: "上穿",
    Operator.CROSSES_BELOW: "下穿",
    Operator.CONSECUTIVE_ABOVE: "均高于",
    Operator.CONSECUTIVE_BELOW: "均低于",
}

#: 与字段无关时 operator 期望的值形态。
#: 注意 `=` 的判定更宽松：若字段声明了 `allowed_values`，则允许用枚举字符串，
#: 具体分支由 `validator.py` 处理（例如 MACD = golden_cross）。
OPERATOR_REQUIREMENTS: dict[Operator, ValueKind] = {
    Operator.GT: "number",
    Operator.GTE: "number",
    Operator.LT: "number",
    Operator.LTE: "number",
    Operator.BETWEEN: "range",
    Operator.EQ: "number",
    Operator.ABOVE: "number",
    Operator.BELOW: "number",
    Operator.RISING: "none",
    Operator.FALLING: "none",
    Operator.STABLE: "none",
    Operator.CROSSES_ABOVE: "field_ref",
    Operator.CROSSES_BELOW: "field_ref",
    Operator.CONSECUTIVE_ABOVE: "field_ref",
    Operator.CONSECUTIVE_BELOW: "field_ref",
}


def expected_value_kind(operator: Operator) -> ValueKind:
    """返回该 operator 期望的值形态。"""
    return OPERATOR_REQUIREMENTS[operator]


def parse_operator(value: object) -> Operator | None:
    """把外部输入解析成 Operator；无法识别返回 None，不抛异常。

    大小写与首尾空白会被忽略，因此 `>=`、`gt`、`GREATER` 之外的写法一律视为非法。
    """
    if not isinstance(value, str):
        return None

    normalized = value.strip().lower()
    aliases = {
        "gt": ">",
        "gte": ">=",
        "ge": ">=",
        "lt": "<",
        "lte": "<=",
        "le": "<=",
        "eq": "=",
        "==": "=",
    }
    normalized = aliases.get(normalized, normalized)

    try:
        return Operator(normalized)
    except ValueError:
        return None
