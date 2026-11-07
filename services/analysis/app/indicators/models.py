r"""技术指标的数据模型与错误类型。

职责边界（Phase 2B-2A 收得很窄）：

- **只承载计算结果**：MA / MACD / RSI / 成交量，全部是**标量**（最新交易日一条）。
- 不包含序列、不包含指标算法（算法在 `series.py`）、不接入筛选引擎。
- 不含任何主观判断：没有评分、没有买卖信号、没有"强势/弱势"之类的标签。

字段类型约定（**同一个字段不会出现数字与字符串混用**）：

| 字段 | 类型 | 取值 |
| --- | --- | --- |
| `ma20` / `ma60` | `float \| None` | 数值；数据不足时为 None |
| `ma20_trend` / `ma60_trend` | `TrendState \| None` | `rising` / `falling` / `stable` |
| `macd` / `macd_dif` / `macd_dea` | `float \| None` | 数值；数据不足时为 None |
| `macd_signal` | `MacdSignal \| None` | `golden_cross` / `death_cross` / `none` |
| `rsi` | `float \| None` | 0-100 |
| `volume` / `volume_ma20` | `float \| None` | 数值 |

价格口径：当前固定为 `raw`（**未复权**）。复权属于后续独立阶段，
本模块不会读取 `adj_factor`，也不会自己推导复权价。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from app._compat import StrEnum


@dataclass(frozen=True, slots=True)
class CrossingWindow:
    """指标层接收的交叉计算计划，不依赖筛选 DSL。"""

    left: str
    right: str
    direction: str
    days: int
    key: str
    coverage_key: str


@dataclass(frozen=True, slots=True)
class ConsecutiveWindow:
    """最新日结束的连续关系计划，与交叉事件窗口分开。"""

    left: str
    right: str
    direction: str
    days: int
    key: str
    coverage_key: str


__all__ = [
    "ConsecutiveWindow",
    "IndicatorInputError",
    "MacdSignal",
    "PriceBasis",
    "TechnicalMetrics",
    "TrendState",
]


class IndicatorInputError(ValueError):
    """输入行情无法用于计算技术指标。

    刻意抛异常而不是静默降级：把「数据不合法」算出一个看起来正常的指标，
    比直接报错危险得多 —— 错误会一路带到筛选与展示层才暴露。
    """


class TrendState(StrEnum):
    """均线趋势状态。

    取值描述的是「状态」，不是「幅度」：本阶段不做斜率阈值、
    不做百分比阈值，也不做任何主观判断。
    """

    RISING = "rising"
    FALLING = "falling"
    STABLE = "stable"


class MacdSignal(StrEnum):
    """MACD 交叉状态。

    只表示**发生交叉的那个交易日**：DIF 连续多日位于 DEA 上方时，
    只有穿越当天是 `golden_cross`，其余交易日是 `none`。
    """

    GOLDEN_CROSS = "golden_cross"
    DEATH_CROSS = "death_cross"
    NONE = "none"


class PriceBasis(StrEnum):
    """价格口径。当前只有未复权一种。"""

    RAW = "raw"


@dataclass(frozen=True, slots=True)
class TechnicalMetrics:
    """某只股票在某个交易日上的技术指标快照。

    所有指标都基于**同一个最新交易日**计算（`trade_date`），
    因此每个字段都附带「用了多少根 K 线」（`bar_count`）——
    只有 20 根 K 线时 MA60 为 None，这个信息必须能被调用方看到。
    """

    symbol: str
    trade_date: date
    #: 参与计算的有效 K 线数量（已去重、已按交易日升序）
    bar_count: int
    #: 价格口径：当前固定 raw（未复权）
    price_basis: PriceBasis

    ma20: float | None
    ma60: float | None
    ma20_trend: TrendState | None
    ma60_trend: TrendState | None

    #: MACD Histogram = 2 × (DIF − DEA)
    macd: float | None
    #: DIF = EMA12 − EMA26
    macd_dif: float | None
    #: DEA = EMA9(DIF)
    macd_dea: float | None
    macd_signal: MacdSignal | None

    #: RSI14（Wilder 平滑）
    rsi: float | None

    #: 最新交易日的成交量
    volume: float | None
    #: 最近 20 个交易日成交量均值
    volume_ma20: float | None

    ma5: float | None = None
    ma10: float | None = None
    ma120: float | None = None
    ma120_trend: TrendState | None = None
    nxx_decision: float | None = None
    nxx_bull: float | None = None
    bbi: float | None = None
    expma12: float | None = None
    expma50: float | None = None
    close: float | None = None
    #: 内部预计算关系（交叉与连续状态），不作为可自由选择的筛选字段暴露。
    ma_crosses: dict[str, str | None] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        """转成对外结构（snake_case；枚举取字符串值）。"""
        return {
            "symbol": self.symbol,
            "trade_date": self.trade_date.isoformat(),
            "bar_count": self.bar_count,
            "price_basis": self.price_basis.value,
            "ma20": self.ma20,
            "ma5": self.ma5,
            "ma10": self.ma10,
            "close": self.close,
            "ma60": self.ma60,
            "ma120": self.ma120,
            "nxx_decision": self.nxx_decision,
            "nxx_bull": self.nxx_bull,
            "bbi": self.bbi,
            "expma12": self.expma12,
            "expma50": self.expma50,
            "ma120_trend": self.ma120_trend.value if self.ma120_trend else None,
            "ma20_trend": self.ma20_trend.value if self.ma20_trend else None,
            "ma60_trend": self.ma60_trend.value if self.ma60_trend else None,
            "macd": self.macd,
            "macd_dif": self.macd_dif,
            "macd_dea": self.macd_dea,
            "macd_signal": self.macd_signal.value if self.macd_signal else None,
            "rsi": self.rsi,
            "volume": self.volume,
            "volume_ma20": self.volume_ma20,
        }
