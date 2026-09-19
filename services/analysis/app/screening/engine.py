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

- 某个条件所需的指标缺失时，该条件判定为 **不满足**，同时 `actual` 为 `null`，
  让调用方能看到「是因为没有数据」而不是「数据不达标」。
- `passed_rules` / `failed_rules` 只是逐个叶子条件的结果。在 OR / NOT 结构下，
  出现 failed 的叶子**不代表**股票被淘汰；股票是否入选只看 `passed`。
"""

from __future__ import annotations

from collections.abc import Sequence

from app.domain.stock import Market
from app.screening.domain.operators import Operator
from app.screening.domain.rules import (
    Condition,
    ConditionGroup,
    LogicOperator,
    RuleNode,
)
from app.screening.models import (
    ConditionOutcome,
    RuleStatistic,
    ScreeningOutcome,
    ScreeningTarget,
    StockEvaluation,
)

__all__ = ["ScreeningEngine"]

#: 不需要 value 的 operator，在引擎里一律判定为不满足
#: （校验阶段已经会拦截这类条件，这里只是防御性兜底）
_NON_COMPARABLE_OPERATORS: frozenset[Operator] = frozenset(
    {Operator.RISING, Operator.FALLING, Operator.STABLE}
)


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
        return ConditionOutcome(
            path=condition.path,
            field=condition.field,
            label=condition.label,
            operator=condition.operator.value,
            expected=condition.value,
            actual=actual,
            passed=self._compare(condition.operator, actual, condition.value),
        )

    def _compare(self, operator: Operator, actual: float | None, expected: object) -> bool:
        """比较单个条件。

        指标缺失（`actual is None`）时一律判定为不满足：
        筛选只基于「确实拿到的数据」，不猜测、不填充默认值。
        """
        if actual is None or operator in _NON_COMPARABLE_OPERATORS:
            return False

        if operator is Operator.BETWEEN:
            if not isinstance(expected, (list, tuple)) or len(expected) != 2:
                return False
            low = _as_float(expected[0])
            high = _as_float(expected[1])
            if low is None or high is None:
                return False
            return low <= actual <= high

        if operator is Operator.EQ and isinstance(expected, str):
            # 枚举取值（例如 MACD = golden_cross）本阶段不可执行，
            # 校验阶段已拦截；这里仅作防御。
            return False

        target_value = _as_float(expected)
        if target_value is None:
            return False

        if operator in (Operator.GT, Operator.ABOVE):
            return actual > target_value
        if operator is Operator.GTE:
            return actual >= target_value
        if operator in (Operator.LT, Operator.BELOW):
            return actual < target_value
        if operator is Operator.LTE:
            return actual <= target_value
        if operator is Operator.EQ:
            return actual == target_value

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
