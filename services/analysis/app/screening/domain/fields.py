"""筛选字段注册表。

字段是 DSL 的「词汇表」：任何条件里的 `field` 都必须在这里登记，
否则校验阶段会直接报 `UNKNOWN_FIELD`。

字段分四类：

| kind | 类别 | Phase 2A 可执行 | 说明 |
| --- | --- | --- | --- |
| `numeric` | 财务 / 估值 | ✅ | 参与真实筛选计算 |
| `trend` | 趋势 | ❌ | 只建立规则类型，趋势判断需要历史时间序列 |
| `technical` | 技术指标 | ❌ | 只建立规则类型，MA/MACD/RSI 等算法尚未实现 |

**不可执行的字段不是「非法字段」**：它们在语法上完全合法，
只是当前阶段无法计算，校验器会以 `UNSUPPORTED_CONDITION` 明确说明原因，
而不是含糊地报一个「字段不存在」。

数据来源说明：本文件只声明字段元信息，不包含任何指标数值。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.screening.domain.operators import Operator

__all__ = [
    "FIELD_REGISTRY",
    "FieldCategory",
    "FieldDefinition",
    "FieldKind",
    "get_field",
    "list_fields",
]


class FieldKind(StrEnum):
    """字段类型，决定值形态与是否可执行。"""

    NUMERIC = "numeric"
    TREND = "trend"
    TECHNICAL = "technical"


class FieldCategory(StrEnum):
    """字段的业务分类，用于前端分组展示。"""

    FINANCIAL = "financial"
    VALUATION = "valuation"
    TREND = "trend"
    TECHNICAL = "technical"


#: 常用 operator 组合。
#: `above` / `below` 是 `>` / `<` 的同义写法，一并允许，避免出现
#: 「operator 注册表里有、但没有任何字段能用」的死配置。
_COMPARISON: frozenset[Operator] = frozenset(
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

#: 趋势字段支持的 operator：只表达状态，不做量级比较
_TREND_OPS: frozenset[Operator] = frozenset(
    {
        Operator.EQ,
        Operator.RISING,
        Operator.FALLING,
        Operator.STABLE,
    }
)

#: 技术字段（MACD 这类同时支持数值比较与枚举取值的）使用的 operator
_TECHNICAL_OPS: frozenset[Operator] = frozenset(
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

_REASON_TECHNICAL = "技术指标计算尚未实现（Phase 2A 只建立规则类型），当前无法执行该条件。"
_REASON_TREND = "趋势判断需要历史时间序列，Phase 2A 只建立规则类型，当前无法执行该条件。"


@dataclass(frozen=True, slots=True)
class FieldDefinition:
    """单个筛选字段的元信息。"""

    name: str
    label: str
    category: FieldCategory
    kind: FieldKind
    operators: frozenset[Operator]
    unit: str = ""
    description: str = ""
    #: 合法数值下界（含），None 表示不限制
    min_value: float | None = None
    #: 合法数值上界（含），None 表示不限制
    max_value: float | None = None
    #: 允许的枚举取值（用于 MACD、趋势等）；为空表示只接受数值
    allowed_values: tuple[str, ...] = ()
    #: 是否支持数值比较（`> >= < <= above below between`，以及数值形态的 `=`）。
    #: 趋势这类「只表达状态」的字段为 False：它们只能用 allowed_values 里的枚举值。
    #: MACD 这类两者都支持的字段为 True。
    numeric_comparable: bool = True
    #: Phase 2A 是否可执行
    executable: bool = True
    #: 不可执行时的原因说明
    unsupported_reason: str = ""

    @property
    def is_numeric(self) -> bool:
        return self.kind is FieldKind.NUMERIC

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "label": self.label,
            "category": self.category.value,
            "kind": self.kind.value,
            "unit": self.unit,
            "description": self.description,
            "min_value": self.min_value,
            "max_value": self.max_value,
            "allowed_values": list(self.allowed_values),
            "numeric_comparable": self.numeric_comparable,
            "executable": self.executable,
            "unsupported_reason": self.unsupported_reason,
            "operators": [op.value for op in sorted(self.operators, key=lambda item: item.value)],
        }


_FIELDS: tuple[FieldDefinition, ...] = (
    # --------------------------------------------------------------- 财务
    FieldDefinition(
        name="revenue",
        label="营业收入",
        category=FieldCategory.FINANCIAL,
        kind=FieldKind.NUMERIC,
        operators=_COMPARISON,
        unit="亿元",
        description="最近一个报告期营业收入",
        min_value=0,
    ),
    FieldDefinition(
        name="revenue_growth",
        label="营业收入增长率",
        category=FieldCategory.FINANCIAL,
        kind=FieldKind.NUMERIC,
        operators=_COMPARISON,
        unit="%",
        description="营业收入同比增长率",
        min_value=-100,
        max_value=10000,
    ),
    FieldDefinition(
        name="net_profit",
        label="净利润",
        category=FieldCategory.FINANCIAL,
        kind=FieldKind.NUMERIC,
        operators=_COMPARISON,
        unit="亿元",
        description="最近一个报告期归母净利润，可为负",
    ),
    FieldDefinition(
        name="net_profit_growth",
        label="净利润增长率",
        category=FieldCategory.FINANCIAL,
        kind=FieldKind.NUMERIC,
        operators=_COMPARISON,
        unit="%",
        description="归母净利润同比增长率，可为负",
        min_value=-1000,
        max_value=10000,
    ),
    FieldDefinition(
        name="roe",
        label="净资产收益率",
        category=FieldCategory.FINANCIAL,
        kind=FieldKind.NUMERIC,
        operators=_COMPARISON,
        unit="%",
        description="ROE，加权平均净资产收益率",
        min_value=-100,
        max_value=1000,
    ),
    FieldDefinition(
        name="operating_cash_flow",
        label="经营活动现金流",
        category=FieldCategory.FINANCIAL,
        kind=FieldKind.NUMERIC,
        operators=_COMPARISON,
        unit="亿元",
        description="经营活动产生的现金流量净额，可为负",
    ),
    FieldDefinition(
        name="debt_ratio",
        label="资产负债率",
        category=FieldCategory.FINANCIAL,
        kind=FieldKind.NUMERIC,
        operators=_COMPARISON,
        unit="%",
        description="总负债 / 总资产",
        min_value=0,
        max_value=100,
    ),
    # --------------------------------------------------------------- 估值
    FieldDefinition(
        name="pe",
        label="市盈率",
        category=FieldCategory.VALUATION,
        kind=FieldKind.NUMERIC,
        operators=_COMPARISON,
        unit="倍",
        description="PE（TTM）。亏损公司可能为负值",
        min_value=-100000,
        max_value=100000,
    ),
    FieldDefinition(
        name="pb",
        label="市净率",
        category=FieldCategory.VALUATION,
        kind=FieldKind.NUMERIC,
        operators=_COMPARISON,
        unit="倍",
        description="PB（MRQ）",
        min_value=0,
        max_value=100000,
    ),
    FieldDefinition(
        name="dividend_yield",
        label="股息率",
        category=FieldCategory.VALUATION,
        kind=FieldKind.NUMERIC,
        operators=_COMPARISON,
        unit="%",
        description="最近一年股息率",
        min_value=0,
        max_value=100,
    ),
    FieldDefinition(
        name="market_cap",
        label="总市值",
        category=FieldCategory.VALUATION,
        kind=FieldKind.NUMERIC,
        operators=_COMPARISON,
        unit="亿元",
        description="总市值",
        min_value=0,
    ),
    # --------------------------------------------------------------- 趋势
    FieldDefinition(
        name="revenue_trend",
        label="营业收入趋势",
        category=FieldCategory.TREND,
        kind=FieldKind.TREND,
        operators=_TREND_OPS,
        description="营业收入变化趋势",
        allowed_values=("rising", "falling", "stable"),
        numeric_comparable=False,
        executable=False,
        unsupported_reason=_REASON_TREND,
    ),
    FieldDefinition(
        name="net_profit_trend",
        label="净利润趋势",
        category=FieldCategory.TREND,
        kind=FieldKind.TREND,
        operators=_TREND_OPS,
        description="净利润变化趋势",
        allowed_values=("rising", "falling", "stable"),
        numeric_comparable=False,
        executable=False,
        unsupported_reason=_REASON_TREND,
    ),
    FieldDefinition(
        name="roe_trend",
        label="ROE 趋势",
        category=FieldCategory.TREND,
        kind=FieldKind.TREND,
        operators=_TREND_OPS,
        description="ROE 变化趋势",
        allowed_values=("rising", "falling", "stable"),
        numeric_comparable=False,
        executable=False,
        unsupported_reason=_REASON_TREND,
    ),
    # --------------------------------------------------------------- 技术
    FieldDefinition(
        name="ma20",
        label="MA20",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS,
        unit="元",
        description="20 日均线",
        executable=False,
        unsupported_reason=_REASON_TECHNICAL,
    ),
    FieldDefinition(
        name="ma60",
        label="MA60",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS,
        unit="元",
        description="60 日均线",
        executable=False,
        unsupported_reason=_REASON_TECHNICAL,
    ),
    FieldDefinition(
        name="macd",
        label="MACD",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS,
        description="MACD 指标，支持数值比较或 golden_cross / dead_cross",
        allowed_values=("golden_cross", "dead_cross"),
        executable=False,
        unsupported_reason=_REASON_TECHNICAL,
    ),
    FieldDefinition(
        name="rsi",
        label="RSI",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS,
        description="相对强弱指标",
        min_value=0,
        max_value=100,
        executable=False,
        unsupported_reason=_REASON_TECHNICAL,
    ),
    FieldDefinition(
        name="volume",
        label="成交量",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS,
        unit="手",
        description="成交量",
        executable=False,
        unsupported_reason=_REASON_TECHNICAL,
    ),
    FieldDefinition(
        name="support",
        label="支撑位",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS,
        unit="元",
        description="支撑位",
        executable=False,
        unsupported_reason=_REASON_TECHNICAL,
    ),
    FieldDefinition(
        name="resistance",
        label="压力位",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS,
        unit="元",
        description="压力位",
        executable=False,
        unsupported_reason=_REASON_TECHNICAL,
    ),
)

#: 字段名 -> 定义
FIELD_REGISTRY: dict[str, FieldDefinition] = {field.name: field for field in _FIELDS}


def get_field(name: str) -> FieldDefinition | None:
    """按字段名取定义；不存在返回 None。"""
    return FIELD_REGISTRY.get(name)


def list_fields() -> tuple[FieldDefinition, ...]:
    """按注册顺序返回全部字段定义。"""
    return _FIELDS
