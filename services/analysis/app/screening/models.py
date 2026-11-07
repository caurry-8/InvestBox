"""筛选相关的数据结构。

这些结构同时定义了 Screening API 的对外契约（`to_dict()` 的输出）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from app.domain.stock import EXCHANGE_SUFFIX, Exchange, Market

__all__ = [
    "ConditionOutcome",
    "DATA_STATUS_EVALUATED",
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


#: 没有取值时的空映射（不可变，可安全共享）
_EMPTY_METRICS: Mapping[str, float] = MappingProxyType({})
_EMPTY_TECHNICAL: Mapping[str, object] = MappingProxyType({})

#: 单只标的的数据状态默认值。
#: 状态枚举定义在 `app.screening.universes`（那里依赖了本模块），
#: 为避免循环导入，这里只保留字符串常量，取值必须与 `TargetDataStatus` 一致。
DATA_STATUS_EVALUATED = "evaluated"


@dataclass(frozen=True, slots=True)
class ScreeningTarget:
    """参与筛选的一只股票及其取值。

    取值分成**三个互不重叠的命名空间**：

    | 命名空间 | 内容 | 来源 |
    | --- | --- | --- |
    | `financial` | 财务标量（营收 / ROE / 增长率 / …） | 财务数据源（Phase 2B-4A 起） |
    | `valuation` | 估值标量（PE / PB / 股息率 / 市值） | 每日指标数据源（`daily_basic`） |
    | `market` | 当日行情指标（涨跌幅 / 换手率 / 量比） | 行情指标源（`daily` + `daily_basic`） |
    | `technical` | 技术指标标量与状态 | `app.indicators` 计算出的 `TechnicalMetrics` |

    分开存放而不是混进一个字典：四者的数据来源、更新频率与缺失原因完全不同，
    混在一起后「这个值为什么是空的」会变得无法回答。也让「本股票池具备哪些能力」
    可以直接由命名空间是否为空推导出来。

    `technical` 里既有数值（`ma20`、`rsi`），也有状态字符串
    （`ma20_trend` 的 `rising` / `macd_signal` 的 `golden_cross`）——
    因此它的值类型是 `object`，具体比较方式由执行器按条件形态决定。
    财务 / 估值 / 行情都是纯数值，类型收得更紧。

    四个命名空间都可以为空：一只标的可能只有行情没有财务，也可能反过来。
    完全没有数据时它就是「不可用」，由股票池层拦在执行器之外。
    """

    symbol: str
    name: str
    market: Market
    exchange: Exchange
    #: 财务字段名 -> 数值
    financial: Mapping[str, float] = _EMPTY_METRICS
    #: 估值字段名 -> 数值
    valuation: Mapping[str, float] = _EMPTY_METRICS
    #: 当日行情指标字段名 -> 数值（涨跌幅 / 换手率 / 量比）
    market_data: Mapping[str, float] = _EMPTY_METRICS
    #: 技术指标字段名 -> 数值或状态字符串；没有技术数据时为空
    technical: Mapping[str, object] = _EMPTY_TECHNICAL

    @property
    def ts_code(self) -> str:
        suffix = EXCHANGE_SUFFIX.get(self.exchange, "")
        return f"{self.symbol}.{suffix}" if suffix else self.symbol

    def value_of(self, field_name: str) -> float | str | None:
        """取字段值；该标的没有这个字段时返回 None。

        查找顺序：先财务、再估值、再当日行情，最后技术指标。四个命名空间不重叠
        （同一个字段名不会同时出现在两个命名空间里），因此顺序不影响结果，
        但显式写出来可以避免以后有人往两边填同一个名字。

        返回 None 只表示「没有这个值」，不表示 0 —— 执行器会把它判定为不满足。
        """
        if field_name == "board":
            from app.screening.boards import classify_board

            return classify_board(self.symbol, self.exchange)
        for namespace in (self.financial, self.valuation, self.market_data):
            value = namespace.get(field_name)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return float(value)

        technical = self.technical.get(field_name)
        if isinstance(technical, (int, float)) and not isinstance(technical, bool):
            return float(technical)
        if isinstance(technical, str):
            return technical
        return None

    def to_summary(self) -> dict[str, object]:
        return {
            "symbol": self.symbol,
            "ts_code": self.ts_code,
            "name": self.name,
            "market": self.market.value,
            "exchange": self.exchange.value,
            **({"trade_date": self.technical["_trade_date"]}
               if "_trade_date" in self.technical else {}),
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

    `data_status` 由上游股票池在交给引擎**之前**判定并带上，
    引擎自己不看它 —— 执行器只做「取值 → operator 判断」。
    """

    target: ScreeningTarget
    passed: bool
    outcomes: tuple[ConditionOutcome, ...]
    #: evaluated / insufficient；`unavailable` 的标的不会进入执行器
    data_status: str = DATA_STATUS_EVALUATED

    @property
    def passed_rules(self) -> tuple[str, ...]:
        return tuple(outcome.label for outcome in self.outcomes if outcome.passed)

    @property
    def failed_rules(self) -> tuple[str, ...]:
        return tuple(outcome.label for outcome in self.outcomes if not outcome.passed)

    def to_dict(self) -> dict[str, object]:
        return {
            **self.target.to_summary(),
            "data_status": self.data_status,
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
    """筛选执行结果（对外返回的完整结构）。

    统计口径刻意把「不符合条件」与「没有数据」分开，否则
    「筛出来 0 只」既可能是真的没有一只满足，也可能是数据根本没拿到：

    | 字段 | 口径 |
    | --- | --- |
    | `universe_size` | 本轮考虑的标的总数（含没有行情的） |
    | `evaluated_count` | 行情与规则所需指标**都齐全**，判断结果可信 |
    | `skipped_count` | 有行情但指标不全（`insufficient`），缺失部分按不满足处理 |
    | `data_unavailable_count` | 数据源没有提供行情（`unavailable`），**未参与判断** |
    | `matched_count` | 符合条件的总数，不受 limit 影响 |

    `evaluated_count + skipped_count + data_unavailable_count == universe_size`。
    """

    universe: str
    capabilities: tuple[str, ...]
    universe_size: int
    evaluated_count: int
    skipped_count: int
    data_unavailable_count: int
    #: 符合条件的总数。注意：它**不受** limit 影响，
    #: 否则「找到 3 只」会在被截断时误导用户。
    matched_count: int
    #: 本次实际返回的入选股票条数
    returned_count: int
    #: 是否因为 limit 而截断
    truncated: bool
    matched: tuple[StockEvaluation, ...]
    failed: tuple[StockEvaluation, ...]
    #: 没有行情、未参与判断的标的（只有摘要信息，不带判断结果）
    unavailable: tuple[ScreeningTarget, ...]
    rule_statistics: tuple[RuleStatistic, ...]
    normalized_rule: dict[str, object]
    data_source: DataSourceDescriptor

    def to_dict(self) -> dict[str, object]:
        return {
            "universe": self.universe,
            "capabilities": list(self.capabilities),
            "universe_size": self.universe_size,
            "evaluated_count": self.evaluated_count,
            "skipped_count": self.skipped_count,
            "data_unavailable_count": self.data_unavailable_count,
            "matched_count": self.matched_count,
            "returned_count": self.returned_count,
            "truncated": self.truncated,
            "matched_stocks": [item.to_dict() for item in self.matched],
            "failed_stocks": [item.to_dict() for item in self.failed],
            "unavailable_stocks": [item.to_summary() for item in self.unavailable],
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
