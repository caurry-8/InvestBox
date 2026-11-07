"""筛选字段注册表。

字段是 DSL 的「词汇表」：任何条件里的 `field` 都必须在这里登记，
否则校验阶段会直接报 `UNKNOWN_FIELD`。

字段按「值形态」（`kind`）与「业务分类」（`category`）两个维度描述：

| kind | 值形态 | 取值 |
| --- | --- | --- |
| `numeric` | 数值 | 财务 / 估值 / 当日行情指标的标量 |
| `trend` | 状态枚举 | `rising` / `falling` / `stable` |
| `technical` | 技术指标 | 数值，或声明了 `allowed_values` 的离散状态 |

**可执行性以 `executable` 为准**（不是 `kind`）：

| 分组 | 可执行 | 说明 |
| --- | --- | --- |
| 财务 / 估值 11 个 | ✅ | 来自模拟指标数据（`mock_metrics.json`） |
| 当日行情 3 个 | ✅ | 来自当日行情指标层（涨跌幅 / 换手率 / 量比） |
| 技术 11 个 | ✅ | 来自 `app/indicators` 的技术指标计算层（Phase 2B-2B 接入） |
| 财务趋势 3 个 | ❌ | 财务指标的历史序列尚未落库 |
| 支撑位 / 压力位 | ❌ | 确定性算法尚未实现 |

**不可执行的字段不是「非法字段」**：它们在语法上完全合法，
只是当前阶段无法计算，校验器会以 `UNSUPPORTED_CONDITION` 明确说明原因，
而不是含糊地报一个「字段不存在」。

数据来源说明：本文件只声明字段元信息，不包含任何指标数值，
也不包含任何指标算法 —— 算法唯一来源是 `app.indicators`。
"""

from __future__ import annotations

from dataclasses import dataclass

from app._compat import StrEnum
from app.screening.domain.operators import CONSECUTIVE_OPERATORS, CROSS_OPERATORS, Operator

MA_FIELDS = ("ma5", "ma10", "ma20", "ma60", "ma120")


def consecutive_reference_fields(field: str) -> tuple[str, ...]:
    return {"nxx_decision": ("nxx_bull",), "expma12": ("expma50",), "close": ("bbi",)}.get(
        field, (),
    )


def cross_reference_fields(field: str, operator: Operator) -> tuple[str, ...]:
    """限定本阶段支持的关系；不把新增指标开放为任意组合。"""
    if field in MA_FIELDS:
        return tuple(name for name in MA_FIELDS if name != field)
    if field == "close":
        return (*MA_FIELDS, "bbi") if operator is Operator.CROSSES_ABOVE else MA_FIELDS
    if field == "nxx_decision":
        return ("nxx_bull",)
    if field == "expma12" and operator is Operator.CROSSES_ABOVE:
        return ("expma50",)
    return ()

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
    ENUM = "enum"


class FieldCategory(StrEnum):
    """字段的业务分类，用于前端分组展示。"""

    FINANCIAL = "financial"
    VALUATION = "valuation"
    TREND = "trend"
    #: 当日行情指标（涨跌幅 / 换手率 / 量比）：数据源直接给出的单日行情字段。
    #: 与技术指标分开：那些是**算出来**的，这三个是数据源给出的，
    #: 两者的数据来源、缺失原因与更新频率都不同。
    MARKET = "market"
    TECHNICAL = "technical"
    IDENTITY = "identity"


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

#: 数值型技术字段使用的 operator。
#: 与财务 / 估值字段一致（含 `between`），因为它们同样是标量。
#: `above` / `below` 是 `>` / `<` 的同义写法。
_TECHNICAL_OPS: frozenset[Operator] = frozenset(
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

#: 只表达离散状态的字段（例如 MACD 金叉 / 死叉）使用的 operator：
#: 只能判等，不能做量级比较，也不能用状态 operator。
_ENUM_ONLY_OPS: frozenset[Operator] = frozenset({Operator.EQ})

#: 趋势字段的状态取值（`MA20 trend` 与财务趋势字段共用）
_TREND_VALUES: tuple[str, ...] = ("rising", "falling", "stable")

_REASON_FINANCIAL_TREND = "财务指标的历史序列尚未落库，当前无法执行该条件。"
_REASON_SUPPORT_RESISTANCE = "支撑位 / 压力位的确定性算法尚未实现，当前无法执行该条件。"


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
    # --------------------------------------------------------------- 行情
    # 以下 3 个是**数据源直接给出的单日行情指标**，定义统一为「最近一个可用
    # 交易日」的那一天：不取 5 日 / 20 日 / 区间口径，也不取历史分位。
    # 数据来源见 `app/datasource/market_provider.py`（Tushare daily + daily_basic）。
    FieldDefinition(
        name="change_pct",
        label="涨跌幅",
        category=FieldCategory.MARKET,
        kind=FieldKind.NUMERIC,
        operators=_COMPARISON,
        unit="%",
        description="最近一个交易日的涨跌幅（相对前一交易日），可为负",
        min_value=-100,
        max_value=1000,
    ),
    FieldDefinition(
        name="turnover_rate",
        label="换手率",
        category=FieldCategory.MARKET,
        kind=FieldKind.NUMERIC,
        operators=_COMPARISON,
        unit="%",
        description="最近一个交易日的换手率；数据源未提供时无值",
        min_value=0,
        max_value=1000,
    ),
    FieldDefinition(
        name="volume_ratio",
        label="量比",
        category=FieldCategory.MARKET,
        kind=FieldKind.NUMERIC,
        operators=_COMPARISON,
        description="最近一个交易日的量比（当日成交量与近期均量之比）；数据源未提供时无值",
        min_value=0,
        max_value=10000,
    ),
    # --------------------------------------------------------------- 趋势
    FieldDefinition(
        name="revenue_trend",
        label="营业收入趋势",
        category=FieldCategory.TREND,
        kind=FieldKind.TREND,
        operators=_TREND_OPS,
        description="营业收入变化趋势",
        allowed_values=_TREND_VALUES,
        numeric_comparable=False,
        executable=False,
        unsupported_reason=_REASON_FINANCIAL_TREND,
    ),
    FieldDefinition(
        name="net_profit_trend",
        label="净利润趋势",
        category=FieldCategory.TREND,
        kind=FieldKind.TREND,
        operators=_TREND_OPS,
        description="净利润变化趋势",
        allowed_values=_TREND_VALUES,
        numeric_comparable=False,
        executable=False,
        unsupported_reason=_REASON_FINANCIAL_TREND,
    ),
    FieldDefinition(
        name="roe_trend",
        label="ROE 趋势",
        category=FieldCategory.TREND,
        kind=FieldKind.TREND,
        operators=_TREND_OPS,
        description="ROE 变化趋势",
        allowed_values=_TREND_VALUES,
        numeric_comparable=False,
        executable=False,
        unsupported_reason=_REASON_FINANCIAL_TREND,
    ),
    # --------------------------------------------------------------- 技术
    # 以下字段由 `app.indicators` 的技术指标计算层提供，
    # 经 `app.screening.technical_adapter` 映射为筛选标的上的取值。
    # 算法唯一来源是 `app.indicators`，执行器只负责「取值 → operator 判断」。
    FieldDefinition(
        name="board", label="市场板块", category=FieldCategory.IDENTITY,
        kind=FieldKind.ENUM, operators=_ENUM_ONLY_OPS,
        allowed_values=("main", "star", "chinext", "beijing"), numeric_comparable=False,
        description="使用现有交易所及证券代码分类，不访问行情接口",
    ),
    FieldDefinition(
        name="nxx_decision", label="NXX 决策线", category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL, operators=CROSS_OPERATORS | CONSECUTIVE_OPERATORS,
        numeric_comparable=False,
        description="EMA((H+L+O+2*C)/5,39)，支持与牛熊线交叉及连续高于/低于",
    ),
    FieldDefinition(
        name="nxx_bull", label="牛熊线", category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL, operators=frozenset(), numeric_comparable=False,
        description="EMA((H+L+O+2*C)/5,99)，仅作为 NXX 比较对象",
    ),
    FieldDefinition(
        name="bbi", label="BBI 多头均线", category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL, operators=frozenset(), numeric_comparable=False,
        description="(MA3+MA6+MA12+MA24)/4，支持股价上穿及连续高于/低于",
    ),
    FieldDefinition(
        name="expma12", label="EXPMA12", category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=frozenset({Operator.CROSSES_ABOVE}) | CONSECUTIVE_OPERATORS,
        numeric_comparable=False, description="EMA(CLOSE,12)，支持上穿及连续高于/低于 EXPMA50",
    ),
    FieldDefinition(
        name="expma50", label="EXPMA50", category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL, operators=frozenset(), numeric_comparable=False,
        description="EMA(CLOSE,50)，仅作为 EXPMA12 的比较对象",
    ),
    FieldDefinition(
        name="close", label="股价（收盘价）", category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS | CROSS_OPERATORS | CONSECUTIVE_OPERATORS,
        unit="元", description="最新有效行情日的未复权收盘价；可与均线发生交叉",
    ),
    FieldDefinition(
        name="ma5",
        label="MA5",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS | CROSS_OPERATORS,
        unit="元",
        description="5 日简单移动平均；交叉事件比较各股票最新及前一个有效行情日",
    ),
    FieldDefinition(
        name="ma10",
        label="MA10",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS | CROSS_OPERATORS,
        unit="元",
        description="10 日简单移动平均；交叉事件比较各股票最新及前一个有效行情日",
    ),
    FieldDefinition(
        name="ma20",
        label="MA20",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS | CROSS_OPERATORS,
        unit="元",
        description="20 日简单移动平均；不足 20 根 K 线时无值",
    ),
    FieldDefinition(
        name="ma60",
        label="MA60",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS | CROSS_OPERATORS,
        unit="元",
        description="60 日简单移动平均；不足 60 根 K 线时无值",
    ),
    FieldDefinition(
        name="ma120",
        label="MA120",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS | CROSS_OPERATORS,
        unit="元",
        description="120 日简单移动平均；不足 120 根有效 K 线时无值",
    ),
    FieldDefinition(
        name="ma120_trend",
        label="MA120 趋势",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TREND,
        operators=_TREND_OPS,
        description="MA120 相对前一根有效日 K 线的方向；不足 121 根时无法判断",
        allowed_values=_TREND_VALUES,
        numeric_comparable=False,
    ),
    FieldDefinition(
        name="ma20_trend",
        label="MA20 趋势",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TREND,
        operators=_TREND_OPS,
        description="MA20 相对前一日的方向：rising / falling / stable",
        allowed_values=_TREND_VALUES,
        numeric_comparable=False,
    ),
    FieldDefinition(
        name="ma60_trend",
        label="MA60 趋势",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TREND,
        operators=_TREND_OPS,
        description="MA60 相对前一日的方向：rising / falling / stable",
        allowed_values=_TREND_VALUES,
        numeric_comparable=False,
    ),
    FieldDefinition(
        name="macd_dif",
        label="MACD DIF",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS,
        description="DIF = EMA12 − EMA26；不足 34 根 K 线时无值",
    ),
    FieldDefinition(
        name="macd_dea",
        label="MACD DEA",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS,
        description="DEA = EMA9(DIF)；不足 34 根 K 线时无值",
    ),
    FieldDefinition(
        name="macd",
        label="MACD",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS,
        description="MACD 柱（Histogram）= 2 × (DIF − DEA)，始终是数值；交叉事件见 macd_signal",
    ),
    FieldDefinition(
        name="macd_signal",
        label="MACD 交叉事件",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_ENUM_ONLY_OPS,
        description="当日是否发生 DIF 穿越 DEA 的事件：golden_cross / death_cross / none",
        allowed_values=("golden_cross", "death_cross", "none"),
        numeric_comparable=False,
    ),
    FieldDefinition(
        name="rsi",
        label="RSI",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS,
        description="RSI14（Wilder 平滑）；不足 15 根 K 线时无值",
        min_value=0,
        max_value=100,
    ),
    FieldDefinition(
        name="volume",
        label="成交量",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS,
        unit="手",
        description="最新交易日的成交量",
    ),
    FieldDefinition(
        name="volume_ma20",
        label="成交量 MA20",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS,
        unit="手",
        description="最近 20 个交易日成交量均值；不足 20 根 K 线时无值",
    ),
    # ---- 以下两个仍然不可执行：没有对应的确定性算法，不伪造支持 ----
    FieldDefinition(
        name="support",
        label="支撑位",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS,
        unit="元",
        description="支撑位（算法尚未实现）",
        executable=False,
        unsupported_reason=_REASON_SUPPORT_RESISTANCE,
    ),
    FieldDefinition(
        name="resistance",
        label="压力位",
        category=FieldCategory.TECHNICAL,
        kind=FieldKind.TECHNICAL,
        operators=_TECHNICAL_OPS,
        unit="元",
        description="压力位（算法尚未实现）",
        executable=False,
        unsupported_reason=_REASON_SUPPORT_RESISTANCE,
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
