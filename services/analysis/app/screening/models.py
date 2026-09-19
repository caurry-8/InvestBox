"""筛选相关的数据结构。

这些结构同时定义了 Screening API 的对外契约（`to_dict()` 的输出）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from app.domain.stock import EXCHANGE_SUFFIX, Exchange, Market

__all__ = [
    "ConditionOutcome",
    "DataSourceDescriptor",
    "RuleIssue",
    "RuleStatistic",
    "ScreeningOutcome",
    "ScreeningResult",
    "ScreeningTarget",
    "StockEvaluation",
    "ValidationReport",
]


# --------------------------------------------------------------------- 通用


@dataclass(frozen=True, slots=True)
class RuleIssue:
    """一条校验问题。

    既用于 `errors` 也用于 `warnings`：两者结构相同，只是严重程度不同。
    """

    code: str
    message: str
    #: 在规则树中的位置，例如 `conditions[1].conditions[0]`
    path: str = ""
    field: str | None = None
    operator: str | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "code": self.code,
            "message": self.message,
            "path": self.path,
        }
        if self.field is not None:
            payload["field"] = self.field
        if self.operator is not None:
            payload["operator"] = self.operator
        return payload


@dataclass(frozen=True, slots=True)
class DataSourceDescriptor:
    """筛选所用数据的来源说明。

    `kind="mock"` 表示这是**模拟数据**，不是真实财务数据，也不是实时行情。
    接口层必须原样透出，避免被误读。
    """

    kind: str
    provider: str
    is_live: bool
    message: str

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "provider": self.provider,
            "is_live": self.is_live,
            "message": self.message,
        }


# --------------------------------------------------------------------- 标的


@dataclass(frozen=True, slots=True)
class ScreeningTarget:
    """参与筛选的一只股票及其指标值。"""

    symbol: str
    name: str
    market: Market
    exchange: Exchange
    #: 字段名 -> 数值
    metrics: Mapping[str, float]

    @property
    def ts_code(self) -> str:
        suffix = EXCHANGE_SUFFIX.get(self.exchange, "")
        return f"{self.symbol}.{suffix}" if suffix else self.symbol

    def value_of(self, field_name: str) -> float | None:
        """取字段值；该标的没有这个指标时返回 None。"""
        value = self.metrics.get(field_name)
        return float(value) if isinstance(value, (int, float)) else None

    def to_summary(self) -> dict[str, object]:
        return {
            "symbol": self.symbol,
            "ts_code": self.ts_code,
            "name": self.name,
            "market": self.market.value,
            "exchange": self.exchange.value,
        }


# --------------------------------------------------------------------- 执行结果


@dataclass(frozen=True, slots=True)
class ConditionOutcome:
    """单个叶子条件在某只股票上的判断结果。"""

    path: str
    field: str
    label: str
    operator: str
    expected: object
    actual: object
    passed: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "field": self.field,
            "label": self.label,
            "operator": self.operator,
            "expected": self.expected,
            "actual": self.actual,
            "passed": self.passed,
        }


@dataclass(frozen=True, slots=True)
class StockEvaluation:
    """某只股票的整体判断结果。

    注意：`passed_rules` / `failed_rules` 只是**逐个叶子条件**的结果，
    用于解释；股票最终是否入选取决于 `passed`（整棵规则树的求值结果）。
    在 OR / NOT 结构下，出现 failed 的叶子并不意味着股票被淘汰。
    """

    target: ScreeningTarget
    passed: bool
    outcomes: tuple[ConditionOutcome, ...]

    @property
    def passed_rules(self) -> tuple[str, ...]:
        return tuple(outcome.label for outcome in self.outcomes if outcome.passed)

    @property
    def failed_rules(self) -> tuple[str, ...]:
        return tuple(outcome.label for outcome in self.outcomes if not outcome.passed)

    def to_dict(self) -> dict[str, object]:
        return {
            **self.target.to_summary(),
            "passed": self.passed,
            "passed_rules": list(self.passed_rules),
            "failed_rules": list(self.failed_rules),
            "conditions": [outcome.to_dict() for outcome in self.outcomes],
        }


@dataclass(frozen=True, slots=True)
class RuleStatistic:
    """某条叶子条件在整个股票池上的通过情况。"""

    path: str
    label: str
    passed_count: int
    failed_count: int

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "label": self.label,
            "passed_count": self.passed_count,
            "failed_count": self.failed_count,
        }


@dataclass(frozen=True, slots=True)
class ScreeningOutcome:
    """引擎的原始输出。

    刻意不包含数据来源等展示信息 —— 那些由接口层补充，
    这样引擎本身可以完全独立地被测试。
    """

    universe_size: int
    #: 符合条件的**总数**，不受 limit 影响
    matched_total: int
    #: 本次返回的入选股票（可能已被 limit 截断）
    matched: tuple[StockEvaluation, ...]
    failed: tuple[StockEvaluation, ...]
    rule_statistics: tuple[RuleStatistic, ...]


@dataclass(frozen=True, slots=True)
class ScreeningResult:
    """筛选执行结果（对外返回的完整结构）。"""

    universe_size: int
    #: 符合条件的总数。注意：它**不受** limit 影响，
    #: 否则「找到 3 只」会在被截断时误导用户。
    matched_count: int
    #: 本次实际返回的入选股票条数
    returned_count: int
    #: 是否因为 limit 而截断
    truncated: bool
    matched: tuple[StockEvaluation, ...]
    failed: tuple[StockEvaluation, ...]
    rule_statistics: tuple[RuleStatistic, ...]
    normalized_rule: dict[str, object]
    data_source: DataSourceDescriptor

    def to_dict(self) -> dict[str, object]:
        return {
            "universe_size": self.universe_size,
            "matched_count": self.matched_count,
            "returned_count": self.returned_count,
            "truncated": self.truncated,
            "matched_stocks": [item.to_dict() for item in self.matched],
            "failed_stocks": [item.to_dict() for item in self.failed],
            "rule_statistics": [item.to_dict() for item in self.rule_statistics],
            "normalized_rule": self.normalized_rule,
            "data_source": self.data_source.to_dict(),
        }


# --------------------------------------------------------------------- 校验结果


@dataclass(frozen=True, slots=True)
class ValidationReport:
    """`/screening/validate` 的返回结构。"""

    valid: bool
    errors: tuple[RuleIssue, ...]
    warnings: tuple[RuleIssue, ...]
    normalized_rule: dict[str, object] | None
    referenced_fields: tuple[str, ...]
    condition_count: int
    max_depth: int

    def to_dict(self) -> dict[str, object]:
        return {
            "valid": self.valid,
            "errors": [issue.to_dict() for issue in self.errors],
            "warnings": [issue.to_dict() for issue in self.warnings],
            "normalized_rule": self.normalized_rule,
            "referenced_fields": list(self.referenced_fields),
            "condition_count": self.condition_count,
            "max_depth": self.max_depth,
        }
