"""ScreeningEngine：确定性筛选执行器。

输入：股票集合 + 已校验的规则树
输出：符合条件的股票 + 每条规则的判断结果

三条不可违背的设计约束：

1. **不返回简单的 true/false**。每只股票都会给出逐条 `conditions` 明细以及
   汇总的 `passed_rules` / `failed_rules`，便于后续做 AI 解释。
2. **筛选与评分严格分离**。本阶段只回答「是否满足用户明确给出的条件」，
   不做任何综合评分、权重排序或投资建议 —— 那属于后续阶段。
3. **完全确定**。给定相同的股票池与规则树，结果永远一致，不含随机性。

求值语义（会体现在返回结果里，务必明确）：

- 某个条件所需的取值缺失时（财务指标没有该字段、技术指标因数据不足为 None），
  该条件判定为 **不满足**，同时 `actual` 为 `null`，
  让调用方能看到「是因为没有数据」而不是「数据不达标」。
- 数值字段按数值比较；状态 / 枚举字段按字符串比较
  （趋势的 `rising` / `falling` / `stable`、MACD 事件的 `golden_cross` 等）。
- `value` 可以是字面量，也可以是字段引用（`{"field_ref": "ma60"}`），
  后者用于字段间比较（`MA20 > MA60`）。
- `passed_rules` / `failed_rules` 只是逐个叶子条件的结果。在 OR / NOT 结构下，
  出现 failed 的叶子**不代表**股票被淘汰；股票是否入选只看 `passed`。

本引擎**不计算任何指标**：只做「取值 → operator 判断」。
MA / MACD / RSI 的算法唯一来源是 `app.indicators`，经
`app.screening.technical_adapter` 映射到 `ScreeningTarget.technical`。
"""

from __future__ import annotations

from collections.abc import Sequence

from app.domain.stock import Market
from app.screening.domain.operators import CONSECUTIVE_OPERATORS, CROSS_OPERATORS, Operator
from app.screening.domain.rules import (
    Condition,
    ConditionGroup,
    LogicOperator,
    RuleNode,
    consecutive_value_key,
    event_value_key,
    field_reference_name,
    is_cross_event,
)
from app.screening.models import (
    ConditionOutcome,
    RuleStatistic,
    ScreeningOutcome,
    ScreeningTarget,
    StockEvaluation,
)

__all__ = ["ScreeningEngine"]

#: 状态类 operator -> 它要求的取值。
#: `MA20 trend rising` 这种写法不带 value，直接和字段的状态字符串比较。
_STATE_OPERATORS: dict[Operator, str] = {
    Operator.RISING: "rising",
    Operator.FALLING: "falling",
    Operator.STABLE: "stable",
}


def _as_float(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


class ScreeningEngine:
    """在给定股票池上执行筛选规则。"""

    def __init__(self, universe: Sequence[ScreeningTarget]) -> None:
        self._universe: tuple[ScreeningTarget, ...] = tuple(universe)

    @property
    def universe_size(self) -> int:
        return len(self._universe)

    @property
    def universe(self) -> Sequence[ScreeningTarget]:
        return self._universe

    def run(
        self,
        rule: RuleNode,
        *,
        market: Market | None = None,
        limit: int | None = None,
        include_failed: bool = True,
    ) -> ScreeningOutcome:
        """执行筛选。

        - `market`：只在该市场的标的上筛选；None 表示不限。
        - `limit`：最多返回多少只**入选**股票；`failed` 不受影响。
        - `include_failed`：是否返回未入选的股票明细。
        """
        candidates = (
            self._universe
            if market is None
            else tuple(item for item in self._universe if item.market is market)
        )

        matched: list[StockEvaluation] = []
        failed: list[StockEvaluation] = []

        for target in candidates:
            evaluation = self._evaluate_target(target, rule)
            if evaluation.passed:
                matched.append(evaluation)
            else:
                failed.append(evaluation)

        statistics = self._build_statistics((*matched, *failed))
        matched_total = len(matched)

        return ScreeningOutcome(
            universe_size=len(candidates),
            matched_total=matched_total,
            matched=tuple(matched[:limit] if limit is not None else matched),
            failed=tuple(failed) if include_failed else (),
            rule_statistics=statistics,
        )

    # ---------------------------------------------------------------- 求值

    def _evaluate_target(self, target: ScreeningTarget, rule: RuleNode) -> StockEvaluation:
        outcomes: list[ConditionOutcome] = []
        passed = self._evaluate_node(rule, target, outcomes)
        return StockEvaluation(target=target, passed=passed, outcomes=tuple(outcomes))

    def _evaluate_node(
        self,
        node: RuleNode,
        target: ScreeningTarget,
        outcomes: list[ConditionOutcome],
    ) -> bool:
        if isinstance(node, Condition):
            outcome = self._evaluate_condition(node, target)
            outcomes.append(outcome)
            return outcome.passed

        if not isinstance(node, ConditionGroup):
            return False

        results = [self._evaluate_node(child, target, outcomes) for child in node.conditions]
        if not results:
            return False

        if node.logic is LogicOperator.AND:
            return all(results)
        if node.logic is LogicOperator.OR:
            return any(results)
        if node.logic is LogicOperator.NOT:
            return not results[0]
        return False

    def _evaluate_condition(
        self, condition: Condition, target: ScreeningTarget
    ) -> ConditionOutcome:
        actual = target.value_of(condition.field)
        if condition.operator in CONSECUTIVE_OPERATORS:
            actual = target.value_of(consecutive_value_key(condition))
        elif is_cross_event(condition):
            reference = field_reference_name(condition.value)
            actual = (
                target.value_of(event_value_key(condition))
                if not reference or reference != condition.field else None
            )
        return ConditionOutcome(
            path=condition.path,
            field=condition.field,
            label=condition.label,
            operator=condition.operator.value,
            expected=condition.value,
            actual=actual,
            passed=self._compare(condition.operator, actual, condition.value, target),
        )

    def _compare(
        self,
        operator: Operator,
        actual: object,
        expected: object,
        target: ScreeningTarget,
    ) -> bool:
        """比较单个条件。

        `actual is None`（没有该字段，或指标因数据不足而没有值）时一律判定为
        **不满足**：筛选只基于「确实拿到的数据」，不猜测、不填充默认值、
        也不会自动缩短窗口去凑一个值出来。
        """
        if actual is None:
            return False

        if operator in CROSS_OPERATORS | CONSECUTIVE_OPERATORS:
            return actual == operator.value

        # 状态类 operator（rising / falling / stable）：这类写法不带 value，
        # 直接把字段的状态字符串与 operator 要求的状态比对。
        state = _STATE_OPERATORS.get(operator)
        if state is not None:
            return isinstance(actual, str) and actual == state

        # 枚举取值比较：两侧都是字符串（例如 MACD 交叉事件 = golden_cross）。
        # 注意 `none` 是一个正常取值，不是「没有数据」。
        if isinstance(expected, str):
            return isinstance(actual, str) and actual == expected

        # 字段间比较（`MA20 > MA60`）：被引用字段同样从本标的取值，
        # 任一侧缺失都判定为不满足。
        reference = field_reference_name(expected)
        if reference is not None:
            return self._compare_numbers(operator, actual, target.value_of(reference))

        return self._compare_numbers(operator, actual, expected)

    @staticmethod
    def _compare_numbers(operator: Operator, actual: object, expected: object) -> bool:
        """数值比较；任一侧不是数值（含 None 与状态字符串）都判定为不满足。

        字面量比较与字段间比较共用这一份实现，避免出现两套各自演化的 evaluator。
        """
        actual_value = _as_float(actual)
        if actual_value is None:
            return False

        if operator is Operator.BETWEEN:
            if not isinstance(expected, (list, tuple)) or len(expected) != 2:
                return False
            low = _as_float(expected[0])
            high = _as_float(expected[1])
            if low is None or high is None:
                return False
            return low <= actual_value <= high

        target_value = _as_float(expected)
        if target_value is None:
            return False

        if operator in (Operator.GT, Operator.ABOVE):
            return actual_value > target_value
        if operator is Operator.GTE:
            return actual_value >= target_value
        if operator in (Operator.LT, Operator.BELOW):
            return actual_value < target_value
        if operator is Operator.LTE:
            return actual_value <= target_value
        if operator is Operator.EQ:
            return actual_value == target_value

        return False

    # ---------------------------------------------------------------- 统计

    def _build_statistics(
        self, evaluations: Sequence[StockEvaluation]
    ) -> tuple[RuleStatistic, ...]:
        """按叶子条件汇总整个股票池的通过 / 不通过数量。"""
        order: list[str] = []
        labels: dict[str, str] = {}
        highlights: dict[str, list[int]] = {}

        for evaluation in evaluations:
            for outcome in evaluation.outcomes:
                if outcome.path not in labels:
                    order.append(outcome.path)
                    labels[outcome.path] = outcome.label
                    highlights[outcome.path] = [0, 0]

                index = 0 if outcome.passed else 1
                highlights[outcome.path][index] += 1

        return tuple(
            RuleStatistic(
                path=path,
                label=labels[path],
                passed_count=highlights[path][0],
                failed_count=highlights[path][1],
            )
            for path in order
        )
