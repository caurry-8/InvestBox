"""把原始 JSON 解析成规则树。

这里只负责**结构**层面：

- 节点是条件还是逻辑组
- `logic` 是否合法
- 条件列表是否为空、NOT 的子节点个数
- 条件总数与嵌套深度是否超限

「字段是否存在、operator 是否适用于该字段、值是否合法」属于
`validator.py` 的职责。两者分开，报错信息才能各说各话、不互相干扰。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.screening.codes import (
    CODE_EMPTY_CONDITIONS,
    CODE_INVALID_LOGIC,
    CODE_INVALID_STRUCTURE,
    CODE_INVALID_VALUE_TYPE,
    CODE_NOT_ARITY,
    CODE_TOO_DEEP,
    CODE_TOO_MANY_CONDITIONS,
    CODE_UNKNOWN_FIELD,
    CODE_UNKNOWN_OPERATOR,
)
from app.screening.domain.operators import Operator, parse_operator
from app.screening.domain.rules import (
    Condition,
    ConditionGroup,
    LogicOperator,
    RuleNode,
    count_conditions,
    rule_depth,
)
from app.screening.models import RuleIssue

__all__ = [
    "MAX_CONDITIONS",
    "MAX_DEPTH",
    "RuleParseResult",
    "parse_rule",
]

#: 单次筛选允许的最大叶子条件数
MAX_CONDITIONS = 50
#: 规则树最大嵌套深度
MAX_DEPTH = 5

_ROOT_PATH = ""

#: 出现任一键即视为逻辑组
_GROUP_KEYS = frozenset({"logic", "conditions"})


@dataclass(frozen=True, slots=True)
class RuleParseResult:
    """解析结果。`issues` 非空时 `rule` 可能为 None 或为「部分可用」的树。"""

    rule: RuleNode | None
    issues: tuple[RuleIssue, ...]

    @property
    def ok(self) -> bool:
        return self.rule is not None and not self.issues


def parse_rule(payload: object) -> RuleParseResult:
    """解析规则树；结构问题会以 `RuleIssue` 列表返回，不抛异常。"""
    issues: list[RuleIssue] = []

    if not isinstance(payload, dict):
        issues.append(RuleIssue(CODE_INVALID_STRUCTURE, "规则根节点必须是一个对象。", _ROOT_PATH))
        return RuleParseResult(None, tuple(issues))

    node = _parse_node(payload, path=_ROOT_PATH, issues=issues)
    if node is None:
        return RuleParseResult(None, tuple(issues))

    total = count_conditions(node)
    if total > MAX_CONDITIONS:
        issues.append(
            RuleIssue(
                CODE_TOO_MANY_CONDITIONS,
                f"条件数量 {total} 超过上限 {MAX_CONDITIONS}。",
                _ROOT_PATH,
            )
        )

    depth = rule_depth(node)
    if depth > MAX_DEPTH:
        issues.append(
            RuleIssue(
                CODE_TOO_DEEP,
                f"嵌套深度 {depth} 超过上限 {MAX_DEPTH}。",
                _ROOT_PATH,
            )
        )

    return RuleParseResult(node, tuple(issues))


def _parse_node(
    payload: dict[str, object], *, path: str, issues: list[RuleIssue]
) -> RuleNode | None:
    if not payload:
        issues.append(RuleIssue(CODE_EMPTY_CONDITIONS, "规则为空：至少要给出一个条件。", path))
        return None

    if _GROUP_KEYS & set(payload.keys()):
        return _parse_group(payload, path=path, issues=issues)

    if "field" not in payload:
        issues.append(
            RuleIssue(
                CODE_INVALID_STRUCTURE,
                "节点既不是条件也不是逻辑组：条件需要 field / operator，逻辑组需要 conditions。",
                path,
            )
        )
        return None

    return _parse_condition(payload, path=path, issues=issues)


def _parse_group(
    payload: dict[str, object], *, path: str, issues: list[RuleIssue]
) -> ConditionGroup | None:
    if "consecutive_days" in payload:
        issues.append(RuleIssue(
            CODE_INVALID_VALUE_TYPE, "consecutive_days 必须设置在连续状态条件上。", path,
        ))
    if "lookback_days" in payload:
        issues.append(RuleIssue(
            CODE_INVALID_VALUE_TYPE, "lookback_days 必须设置在交叉条件上，不能放在逻辑组上。", path,
        ))
    logic = _parse_logic(payload.get("logic"), path=path, issues=issues)
    if logic is None:
        return None

    raw_conditions = payload.get("conditions")
    if raw_conditions is None:
        issues.append(RuleIssue(CODE_EMPTY_CONDITIONS, "逻辑组缺少 conditions 字段。", path))
        return None

    if not isinstance(raw_conditions, list):
        issues.append(RuleIssue(CODE_INVALID_STRUCTURE, "conditions 必须是数组。", path))
        return None

    if not raw_conditions:
        issues.append(RuleIssue(CODE_EMPTY_CONDITIONS, "条件列表不能为空。", path))
        return None

    if logic is LogicOperator.NOT and len(raw_conditions) != 1:
        issues.append(RuleIssue(CODE_NOT_ARITY, "NOT 必须且只能包含一个子条件。", path))
        return None

    children: list[RuleNode] = []
    for index, item in enumerate(raw_conditions):
        child_path = f"conditions[{index}]" if not path else f"{path}.conditions[{index}]"

        if not isinstance(item, dict):
            issues.append(RuleIssue(CODE_INVALID_STRUCTURE, "条件项必须是对象。", child_path))
            continue

        child = _parse_node(item, path=child_path, issues=issues)
        if child is not None:
            children.append(child)

    if not children:
        return None

    return ConditionGroup(logic=logic, conditions=tuple(children), path=path)


def _parse_logic(raw: object, *, path: str, issues: list[RuleIssue]) -> LogicOperator | None:
    # 顶层省略 logic 时默认按 AND 处理
    if raw is None:
        return LogicOperator.AND

    if not isinstance(raw, str):
        issues.append(
            RuleIssue(
                CODE_INVALID_LOGIC,
                f"logic 必须是字符串，当前为 {type(raw).__name__}。",
                path,
            )
        )
        return None

    try:
        return LogicOperator(raw.strip().lower())
    except ValueError:
        issues.append(
            RuleIssue(
                CODE_INVALID_LOGIC,
                f"logic 只能是 and / or / not，当前为 {raw!r}。",
                path,
            )
        )
        return None


def _parse_condition(
    payload: dict[str, object], *, path: str, issues: list[RuleIssue]
) -> Condition | None:
    raw_field = payload.get("field")
    if not isinstance(raw_field, str) or not raw_field.strip():
        issues.append(RuleIssue(CODE_UNKNOWN_FIELD, "field 必须是非空字符串。", path))
        return None

    field = raw_field.strip()

    raw_operator = payload.get("operator")
    operator: Operator | None = parse_operator(raw_operator)
    if operator is None:
        issues.append(
            RuleIssue(
                CODE_UNKNOWN_OPERATOR,
                f"无法识别的 operator：{raw_operator!r}。支持的取值见 /screening/fields。",
                path,
                field=field,
            )
        )
        return None

    lookback = payload.get("lookback_days")
    if "lookback_days" in payload and (type(lookback) is not int):
        issues.append(RuleIssue(
            CODE_INVALID_VALUE_TYPE, "lookback_days 必须是 1-20 的整数。", path,
        ))
        return None
    consecutive = payload.get("consecutive_days")
    if "consecutive_days" in payload and type(consecutive) is not int:
        issues.append(RuleIssue(
            CODE_INVALID_VALUE_TYPE, "consecutive_days 必须是 1-20 的整数。", path,
        ))
        return None
    return Condition(
        field=field,
        operator=operator,
        value=payload.get("value"),
        path=path,
        lookback_days=lookback,
        consecutive_days=consecutive,
    )
